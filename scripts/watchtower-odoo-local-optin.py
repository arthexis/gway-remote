#!/usr/bin/env python3
"""Owner-approved existing Odoo identity handoff. Secrets never leave SSH stdin."""
from http.client import HTTPConnection
import json
import os
from pathlib import Path
import pwd
import re
import runpy
import stat
import subprocess
import sys
import tempfile
from urllib.parse import urlsplit
from urllib.error import HTTPError
from urllib.request import urlopen
from xmlrpc.client import Fault, ProtocolError, ServerProxy, Transport

SSH = ("ssh", "-T", "-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=yes",
       "-o", "ConnectTimeout=8", "gelectriic.com")
SOURCE = Path("/opt/odoo-gelectriic/releases/04226e24f6ad9546129de1dc3cbb02464621d7f9/bin/odoo-credentials")
READER = Path("/opt/odoo-gelectriic-watchtower/current")
ODOO_REVISION = "fb9b06a37397824a8af4008e389e3ecd87e67325"
SECRETS = Path("/etc/gway-odoo-local-read")
SECRET = SECRETS / "odoo-read.json"
DROP = Path("/etc/systemd/system/gway-mcp-gateway.service.d/96-odoo-local-read.conf")
FLAG = b"[Service]\nEnvironment=GWAY_ODOO_WATCHTOWER_LOCAL_READ=1\n"
SOCKET = "gway-odoo-local-read.socket"

PROBE = r"""
import json,socket
with socket.socket(socket.AF_UNIX,socket.SOCK_STREAM) as session:
    session.settimeout(10)
    session.connect("/run/gway-odoo-reads.sock")
    session.sendall(b'{"operation":"crm_opportunity_search","arguments":{"query":"zz-gway-route-pilot-20261206-7f3a","limit":3,"offset":0}}\n')
    with session.makefile("rb") as stream:
        reply = json.loads(stream.readline(8193))
assert reply == {"result":[]}
print("odoo_read_probe=passed")
"""


def run(*args, payload=None, timeout=15):
    return subprocess.run(args, check=True, capture_output=True, input=payload, timeout=timeout).stdout


def admin(*args, timeout=18):
    return run("/usr/bin/sudo", "-n", *args, timeout=timeout)


def require_absent(path):
    out = subprocess.run(("sudo", "-n", "stat", "--", str(path)), capture_output=True,
                         env={"LC_ALL": "C"}, timeout=5)
    if out.returncode != 1 or b"No such file or directory" not in out.stderr:
        raise ValueError("unexpected existing credential or drop-in")


def validate_identity(value):
    if (type(value) is not dict or set(value) != {"url", "database", "username", "password"}
            or not all(type(x) is str and 0 < len(x) <= 1024 for x in value.values())):
        raise ValueError("incomplete Odoo identity")
    origin = urlsplit(value["url"])
    if (origin.scheme != "https" or origin.hostname not in ("www.gelectriic.com", "gelectriic.com")
            or origin.username is not None or origin.password is not None or origin.query
            or origin.fragment):
        raise ValueError("unexpected production Odoo identity origin")
    return value


def read_approved_identity():
    root = SOURCE.parents[1]
    if Path("/opt/odoo-gelectriic/current").resolve(strict=True) != root:
        raise ValueError("unexpected 001 credential helper revision")
    for path in (root.parent, root, SOURCE.parent, SOURCE):
        info = path.lstat()
        if info.st_uid != 0 or info.st_mode & 0o022 or stat.S_ISLNK(info.st_mode):
            raise PermissionError("untrusted credential helper")
    # Same commercial identity already used by crm_opportunity_search on 001.
    helper = runpy.run_path(str(SOURCE))
    helper["verify_key"]()
    return validate_identity(helper["decrypt"]("quotation"))


def local_origin(value):
    # The documented Odoo system unit must be active. Only its explicit HTTP
    # port or the standard loopback port is considered; never scan hosts/ports.
    run("systemctl", "is-active", "--quiet", "www.gelectriic.com.service")
    raw = run("systemctl", "show", "-p", "ExecStart", "--value", "www.gelectriic.com.service")
    ports = set(re.findall(rb"--(?:http|xmlrpc)-port(?:=|\s+)([1-9][0-9]{0,4})(?=\s|;|$)", raw))
    candidates = [int(p) for p in ports] if ports else [8069]
    if len(candidates) != 1 or not 1 <= candidates[0] <= 65535:
        raise ValueError("could not identify approved local Odoo endpoint")
    origin = f"http://127.0.0.1:{candidates[0]}"
    # A bound on this fixed endpoint without touching the native Odoo service.
    class LocalDeadline(Transport):
        def make_connection(self, host):
            if host != f"127.0.0.1:{candidates[0]}":
                raise ValueError("unexpected XML-RPC loopback host")
            return HTTPConnection(host, timeout=4)
    with ServerProxy(origin + "/xmlrpc/2/common", allow_none=True, transport=LocalDeadline()) as server:
        version = server.version()
    if type(version) is not dict or not str(version.get("server_version", "")).startswith("16."):
        raise ValueError("not the expected Odoo loopback service")
    return origin


def watchtower_prepare(value):
    if pwd.getpwuid(os.geteuid()).pw_name != "ubuntu":
        raise PermissionError("not the existing operator")
    run("systemctl", "is-active", "--quiet", "gway-mcp-gateway.service")
    if READER.resolve(strict=True) != READER.parent / "releases" / ODOO_REVISION:
        raise ValueError("unexpected staged Odoo reader")
    require_absent(SECRETS)
    require_absent(DROP)
    # Never disclose the authenticated identity or include it in arguments.
    value = dict(validate_identity(value))
    value["url"] = local_origin(value)
    heartbeat = subprocess.run(("systemctl", "is-active", "--quiet", SOCKET),
                               capture_output=True, timeout=5)
    if heartbeat.returncode not in (3, 4):
        raise RuntimeError("Odoo reader must be inactive before provisioning")
    os.umask(0o077)
    with tempfile.TemporaryDirectory(prefix="gway-odoo-optin-") as directory:
        root = Path(directory)
        secret, flag = root / "credential", root / "gateway.conf"
        secret.write_text(json.dumps(value, separators=(",", ":")))
        flag.write_bytes(FLAG)
        admin("install", "-d", "-o", "root", "-g", "root", "-m", "0700", str(SECRETS))
        stages = []
        try:
            admin("install", "-o", "root", "-g", "root", "-m", "0600", str(secret), str(SECRET))
            admin("systemctl", "start", SOCKET)
            stages.append("started")
            # The gateway account can send the request but cannot read SECRET.
            result = run("sudo", "-n", "-u", "gway-mcp-gateway", "-g", "gway-mcp-read",
                         "/usr/bin/python3", "-I", "-", payload=PROBE.encode(), timeout=14)
            if result.splitlines() != [b"odoo_read_probe=passed"]:
                raise RuntimeError("fixed opportunity read did not pass")
            admin("systemctl", "enable", SOCKET)
            stages.append("enabled")
            if DROP.parent.is_symlink() or not DROP.parent.is_dir():
                raise ValueError("unexpected gateway drop-in directory")
            stages.append("drop_install_attempted")
            admin("install", "-o", "root", "-g", "root", "-m", "0644", str(flag), str(DROP))
            admin("systemctl", "daemon-reload")  # Stage only; the running gateway stays up.
        except Exception:
            # Remove only paths and the service state created by this attempt.
            if "drop_install_attempted" in stages:
                admin("rm", "-f", "--", str(DROP))
                admin("systemctl", "daemon-reload")
            if "enabled" in stages:
                admin("systemctl", "disable", SOCKET)
            if "started" in stages:
                admin("systemctl", "stop", SOCKET, "gway-odoo-local-read.service")
            admin("rm", "-f", "--", str(SECRET))
            admin("rmdir", "--", str(SECRETS))
            raise
    print("watchtower_odoo_local_prepare=passed", flush=True)


GATEWAY = "gway-mcp-gateway.service"
RUNTIME = "7e95af3d11f949739c8bdbcaf3ba5c14d4a3da2e"
LIVE_FLAG = "GWAY_ODOO_WATCHTOWER_LOCAL_READ=1"


def flag_loaded(flag=LIVE_FLAG):
    pid = run("systemctl", "show", "-p", "MainPID", "--value", GATEWAY).strip()
    if not re.fullmatch(rb"[1-9][0-9]{0,8}", pid):
        raise RuntimeError("gateway process not active")
    # Exit status only. Never send the process environment or any bearer value.
    result = subprocess.run(("sudo", "-n", "grep", "-zFxq", flag,
                             f"/proc/{pid.decode()}/environ"),
                            capture_output=True, timeout=5)
    if result.returncode not in (0, 1):
        raise PermissionError("could not verify existing gateway flag")
    return result.returncode == 0


def gateway_health():
    import time
    for _ in range(8):
        try:
            with urlopen("http://127.0.0.1:19010/mcp", timeout=2):
                pass
        except HTTPError as error:
            if error.code == 405:
                return
        except OSError:
            pass
        time.sleep(0.5)
    raise RuntimeError("gateway health check failed")


def watchtower_reconcile():
    if pwd.getpwuid(os.geteuid()).pw_name != "ubuntu":
        raise PermissionError("not the existing operator")
    if os.readlink("/opt/gway-mcp/current") != "releases/" + RUNTIME:
        raise ValueError("unreviewed gateway runtime")
    details = DROP.lstat()
    if not stat.S_ISREG(details.st_mode) or details.st_uid != 0 or details.st_mode & 0o022:
        raise PermissionError("foreign gateway override")
    if admin("cat", "--", str(DROP)) != FLAG:
        raise ValueError("unexpected gateway override")
    run("systemctl", "is-active", "--quiet", SOCKET)
    gateway_health()
    if flag_loaded():
        print("watchtower_odoo_reconcile=already_loaded")
        return
    admin("systemctl", "daemon-reload")
    try:
        admin("systemctl", "restart", GATEWAY)
        gateway_health()
        if not flag_loaded():
            raise RuntimeError("approved flag did not load")
    except Exception:
        # Restore the previous SSH-backed behavior and verify its gateway.
        admin("rm", "--", str(DROP))
        admin("systemctl", "daemon-reload")
        admin("systemctl", "restart", GATEWAY)
        gateway_health()
        raise RuntimeError("gateway reverted to pre-opt-in route") from None
    print("watchtower_odoo_reconcile=loaded")



def gateway_invocation():
    run("systemctl", "is-active", "--quiet", SOCKET)
    run("systemctl", "is-active", "--quiet", GATEWAY)
    invocation = run("systemctl", "show", "-p", "InvocationID", "--value", GATEWAY).strip()
    if not re.fullmatch(rb"[0-9a-f]{32}", invocation) or invocation == b"0" * 32:
        raise RuntimeError("gateway invocation unavailable")
    return invocation.decode("ascii")


def watchtower_verify(label="local"):
    if pwd.getpwuid(os.geteuid()).pw_name != "ubuntu":
        raise PermissionError("not the existing operator")
    invocation = gateway_invocation()
    logs = admin("journalctl", "--no-pager", "-o", "cat",
                 "--since", "5 minutes ago", "-n", "600",
                 "_SYSTEMD_UNIT=" + GATEWAY, "_SYSTEMD_INVOCATION_ID=" + invocation)
    if gateway_invocation() != invocation:
        raise RuntimeError("gateway changed during verification")
    marker = {"local": b"watchtower_odoo_local_read=returned",
              "vehicle": b"watchtower_odoo_vehicle_read=returned",
              "quote": b"watchtower_odoo_quote_search=returned",
              "blog": b"watchtower_odoo_blog_read=returned",
              "preview": b"watchtower_odoo_preview=template_missing"}[label]
    count = sum(line == marker for line in logs.splitlines())
    if not count:
        raise RuntimeError("gateway did not use the local route")
    print(f"watchtower_odoo_{label}_verified={count}", flush=True)


CRM_DROP = DROP.with_name("97-odoo-local-crm.conf")
CRM_FLAG = b"[Service]\nEnvironment=GWAY_ODOO_WATCHTOWER_CRM_READS=1\n"
CRM_PROBE = r"""
import json, socket
cases = (
    ("crm_opportunity_search", {"query": "zz-watchtower-crm-probe", "limit": 1}, False),
    ("crm_opportunity_get", {"id": 2147483647}, False),
    ("crm_stage_list", {"limit": 1}, True),
    ("crm_team_list", {"limit": 1}, True),
)
for operation, args, required in cases:
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
        client.settimeout(10)
        client.connect("/run/gway-odoo-reads.sock")
        client.sendall(json.dumps({"operation": operation, "arguments": args}).encode() + b"\n")
        with client.makefile("rb") as stream:
            reply = json.loads(stream.readline(262146))
    assert set(reply) == {"result"} and type(reply["result"]) is list
    assert len(reply["result"]) <= 1 and (not required or reply["result"])
print("crm_probe=passed")
"""


VEHICLE_DROP = DROP.with_name("98-odoo-local-vehicles.conf")
VEHICLE_FLAG = b"[Service]\nEnvironment=GWAY_ODOO_WATCHTOWER_VEHICLE_READS=1\n"
VEHICLE_PROBE = CRM_PROBE.replace(
    '    ("crm_team_list", {"limit": 1}, True),',
    '    ("crm_team_list", {"limit": 1}, True),\n'
    '    ("vehicle_get", {"id": 2147483647}, False),\n'
    '    ("vehicle_search", {"query": "ZZZZZZZZZZZZZZZZZ", "field": "vin", "limit": 1}, False),'
)


QUOTE_DROP = DROP.with_name("99-odoo-local-quotes.conf")
QUOTE_FLAG = b"[Service]\nEnvironment=GWAY_ODOO_WATCHTOWER_QUOTE_SEARCH=1\n"
QUOTE_PROBE = VEHICLE_PROBE.replace(
    '    ("vehicle_search", {"query": "ZZZZZZZZZZZZZZZZZ", "field": "vin", "limit": 1}, False),',
    '    ("vehicle_search", {"query": "ZZZZZZZZZZZZZZZZZ", "field": "vin", "limit": 1}, False),\n'
    '    ("quotation_search", {"query": "zz-watchtower-quotation-probe-71c8", "limit": 1}, False),'
)


BLOG_DROP = DROP.with_name("99-odoo-local-blog.conf")
BLOG_FLAG = b"[Service]\nEnvironment=GWAY_ODOO_WATCHTOWER_BLOG_READS=1\n"
BLOG_PROBE = QUOTE_PROBE.replace(
    '    ("quotation_search", {"query": "zz-watchtower-quotation-probe-71c8", "limit": 1}, False),',
    '    ("quotation_search", {"query": "zz-watchtower-quotation-probe-71c8", "limit": 1}, False),\n'
    '    ("blog_post_get", {"id": 2147483647}, False),\n'
    '    ("blog_post_search", {"query": "zz-watchtower-blog-probe-f1c9", "limit": 1}, False),'
)


PREVIEW_DROP = DROP.with_name("99-odoo-local-preview.conf")
PREVIEW_FLAG = b"[Service]\nEnvironment=GWAY_ODOO_WATCHTOWER_PREVIEW=1\n"
PREVIEW_PROBE = BLOG_PROBE.replace('print("crm_probe=passed")', r"""
with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
    client.settimeout(10)
    client.connect("/run/gway-odoo-reads.sock")
    params = {"operation": "quotation_preview", "arguments": {"manifest": {
        "template_id": 2147483647, "customer": {"name": "Fixture preview probe"}}}}
    client.sendall(json.dumps(params).encode() + b"\n")
    with client.makefile("rb") as stream:
        reply = json.loads(stream.readline(262146))
assert reply == {"error": "quotation_preview_template_missing"}
print("crm_probe=passed")
""")


def trusted_release(root, revision):
    release = root / "releases" / revision
    for path in (root, root / "releases", release, release / "bin",
                 release / "bin" / "odoo-watchtower-read", release / "bin" / "odoo-mcp"):
        details = path.lstat()
        if details.st_uid != 0 or details.st_mode & 0o022 or stat.S_ISLNK(details.st_mode):
            raise PermissionError("untrusted Odoo release path")
    return release


def probe_reads(label):
    program = {"crm": CRM_PROBE, "vehicle": VEHICLE_PROBE, "quote": QUOTE_PROBE, "blog": BLOG_PROBE, "preview": PREVIEW_PROBE}[label]
    if admin("/usr/bin/python3", "-I", "-c", program, timeout=45).strip() != b"crm_probe=passed":
        raise RuntimeError("unexpected CRM verification receipt")


def reader_pin(path):
    info = path.lstat()
    if info.st_uid != 0 or not stat.S_ISLNK(info.st_mode):
        raise PermissionError("untrusted active Odoo pin")
    return info.st_dev, info.st_ino, path.resolve(strict=True)


def require_pin(expected):
    if reader_pin(READER) != expected:
        raise RuntimeError("Odoo reader publication changed, reconciliation required")


def verify_override(path, flag):
    info = path.lstat()
    if (not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022
            or admin("cat", "--", str(path)) != flag):
        raise RuntimeError("Odoo override changed, reconciliation required")
    return info.st_dev, info.st_ino


def watchtower_upgrade(revision, label="crm"):
    if pwd.getpwuid(os.geteuid()).pw_name != "ubuntu":
        raise PermissionError("not the existing operator")
    if admin("cat", "--", str(DROP)) != FLAG or not flag_loaded():
        raise ValueError("existing local opportunity route is not active")
    if label != "crm" and (CRM_DROP.is_symlink() or CRM_DROP.stat().st_uid != 0
                    or admin("cat", "--", str(CRM_DROP)) != CRM_FLAG
                    or not flag_loaded("GWAY_ODOO_WATCHTOWER_CRM_READS=1")):
        raise ValueError("existing CRM route is not active")
    if label in ("quote", "blog", "preview") and (VEHICLE_DROP.is_symlink() or VEHICLE_DROP.stat().st_uid != 0
                             or admin("cat", "--", str(VEHICLE_DROP)) != VEHICLE_FLAG
                             or not flag_loaded("GWAY_ODOO_WATCHTOWER_VEHICLE_READS=1")):
        raise ValueError("existing vehicle route is not active")
    if label in ("blog", "preview") and (QUOTE_DROP.is_symlink() or QUOTE_DROP.stat().st_uid != 0
                            or admin("cat", "--", str(QUOTE_DROP)) != QUOTE_FLAG
                            or not flag_loaded("GWAY_ODOO_WATCHTOWER_QUOTE_SEARCH=1")):
        raise ValueError("existing quotation route is not active")
    if label == "preview" and (BLOG_DROP.is_symlink() or BLOG_DROP.stat().st_uid != 0
                               or admin("cat", "--", str(BLOG_DROP)) != BLOG_FLAG
                               or not flag_loaded("GWAY_ODOO_WATCHTOWER_BLOG_READS=1")):
        raise ValueError("existing Manuales route is not active")
    drop, flag = {"crm": (CRM_DROP, CRM_FLAG), "vehicle": (VEHICLE_DROP, VEHICLE_FLAG),
                  "quote": (QUOTE_DROP, QUOTE_FLAG), "blog": (BLOG_DROP, BLOG_FLAG),
                  "preview": (PREVIEW_DROP, PREVIEW_FLAG)}[label]
    run("systemctl", "is-active", "--quiet", SOCKET)
    gateway_health()
    root = READER.parent
    candidate = trusted_release(root, revision)
    if label in ("quote", "blog", "preview"):
        helper = {"quote": "odoo-quotation-search", "blog": "odoo-blog",
                  "preview": "odoo-template-quotation"}[label]
        search_file = (candidate / "bin" / helper).lstat()
        if (not stat.S_ISREG(search_file.st_mode) or search_file.st_uid != 0
                or search_file.st_mode & 0o022):
            raise PermissionError("untrusted bounded read helper")
    prepared = root / "prepared"
    if prepared.lstat().st_uid != 0 or not prepared.is_symlink() or prepared.resolve() != candidate:
        raise ValueError("exact verified Odoo revision was not staged")
    original = reader_pin(READER)
    old = original[2]
    if not re.fullmatch("[0-9a-f]{40}", old.name) or trusted_release(root, old.name) != old:
        raise ValueError("unexpected active Odoo revision")
    service = "gway-odoo-local-read.service"
    if drop.exists() or drop.is_symlink():
        if old != candidate:
            raise PermissionError("unexpected Odoo override")
        existing = verify_override(drop, flag)
        probe_reads(label)
        require_pin(original)
        if verify_override(drop, flag) != existing:
            raise RuntimeError("Odoo override replaced")
        print(f"watchtower_odoo_{label}_upgrade=already_staged")
        return
    tmp = root / f".{label}-upgrade-current"

    def point(target, expected):
        admin("ln", "-s", "--", str(target), str(tmp))
        try:
            staged = reader_pin(tmp)
            if staged[2] != target:
                raise RuntimeError("unexpected staged Odoo reader")
            require_pin(expected)
            admin("mv", "-Tf", "--", str(tmp), str(READER))
            require_pin(staged)
            return staged
        finally:
            admin("rm", "-f", "--", str(tmp))

    published = point(candidate, original) if old != candidate else original
    installed = None
    drop_started = False
    try:
        admin("systemctl", "restart", service)
        probe_reads(label)
        require_pin(published)
        require_absent(drop)
        drop_started = True
        run("/usr/bin/sudo", "-n", "/usr/bin/tee", str(drop), payload=flag)
        installed = verify_override(drop, flag)
        admin("systemctl", "daemon-reload")
        require_pin(published)
        if verify_override(drop, flag) != installed:
            raise RuntimeError("Odoo override replaced")
    except Exception:
        require_pin(published)
        if installed is not None and not drop.exists():
            raise RuntimeError("Odoo override disappeared, reconciliation required") from None
        if drop_started and (drop.exists() or drop.is_symlink()):
            if installed is None or verify_override(drop, flag) != installed:
                raise RuntimeError("Odoo override changed, reconciliation required") from None
            admin("rm", "-f", "--", str(drop))
            admin("systemctl", "daemon-reload")
            require_absent(drop)
        restored = point(old, published) if old != candidate else original
        admin("systemctl", "restart", service)
        if label != "crm":
            probe_reads({"vehicle": "crm", "quote": "vehicle", "blog": "quote", "preview": "blog"}[label])
        elif admin("/usr/bin/python3", "-I", "-c", PROBE).strip() != b"odoo_read_probe=passed":
            raise RuntimeError("Odoo sidecar rollback probe failed") from None
        require_pin(restored)
        raise RuntimeError("Odoo sidecar upgrade reverted") from None
    print(f"watchtower_odoo_{label}_upgrade=staged")


def gateway_payload():
    source = Path(__file__)
    return "\n".join(p.read_text() for p in (
        source.with_name("gateway_config_transaction.py"),
        source.with_name("odoo_reader_transaction.py"), source))


def main():
    if len(sys.argv) > 1 and sys.argv[1].startswith("watchtower-") and not sys.argv[1].startswith("watchtower-verify"):
        gateway_transaction()
        reader_transaction()
    upgrades = {"upgrade": "crm", "upgrade-vehicles": "vehicle", "upgrade-quotes": "quote", "upgrade-blog": "blog", "upgrade-preview": "preview"}
    phases = {*upgrades, *("watchtower-" + p for p in upgrades)}
    if len(sys.argv) == 3 and sys.argv[1] in phases:
        phase = sys.argv[1]
        label = upgrades[phase.removeprefix("watchtower-")]
        revision = sys.argv[2]
        if not re.fullmatch("[0-9a-f]{40}", revision):
            raise ValueError("require exact Odoo revision")
        if phase.startswith("watchtower-"):
            return watchtower_upgrade(revision, label)
        if (pwd.getpwuid(os.geteuid()).pw_name != "arthe"
                or run("hostname", "-s").strip() != b"gway-001"):
            raise PermissionError("unapproved operator")
        output = run(*SSH, "/usr/bin/python3 -I - watchtower-" + phase + " " + revision,
                     payload=gateway_payload().encode(), timeout=95)
        prefix = f"watchtower_odoo_{label}_upgrade=".encode()
        if output.strip() not in (prefix + b"staged", prefix + b"already_staged"):
            raise RuntimeError("no unique CRM upgrade receipt")
        print(output.decode().strip())
        return
    if sys.argv[1:] == ["watchtower-prepare"]:
        return watchtower_prepare(IDENTITY)
    verifiers = {"watchtower-verify": "local", "watchtower-verify-vehicles": "vehicle",
                 "watchtower-verify-quotes": "quote", "watchtower-verify-blog": "blog", "watchtower-verify-preview": "preview"}
    if len(sys.argv) == 2 and sys.argv[1] in verifiers:
        return watchtower_verify(verifiers[sys.argv[1]])
    if sys.argv[1:] == ["watchtower-reconcile"]:
        return watchtower_reconcile()
    if (sys.argv[1:] not in (["prepare"], ["verify"], ["verify-vehicles"], ["verify-quotes"], ["verify-blog"], ["verify-preview"], ["reconcile"])
            or pwd.getpwuid(os.geteuid()).pw_name != "arthe"
            or run("hostname", "-s").strip() != b"gway-001"):
        raise PermissionError("unapproved operator or phase")
    prepared = sys.argv[1] == "prepare"
    identity = read_approved_identity() if prepared else None
    # Inputs encrypted in the strict host-key-pinned SSH connection; no
    # password in command arguments, environment, workflow inputs or outputs.
    code = ("IDENTITY = " + repr(identity) + "\n" + gateway_payload()).encode()
    output = run(*SSH, "/usr/bin/python3 -I - watchtower-" + sys.argv[1], payload=code, timeout=52)
    rules = {
        "prepare": rb"watchtower_odoo_local_prepare=passed",
        "verify": rb"watchtower_odoo_local_verified=[1-9][0-9]{0,2}",
        "verify-vehicles": rb"watchtower_odoo_vehicle_verified=[1-9][0-9]{0,2}",
        "verify-quotes": rb"watchtower_odoo_quote_verified=[1-9][0-9]{0,2}",
        "verify-blog": rb"watchtower_odoo_blog_verified=[1-9][0-9]{0,2}",
        "verify-preview": rb"watchtower_odoo_preview_verified=[1-9][0-9]{0,2}",
        "reconcile": rb"watchtower_odoo_reconcile=(loaded|already_loaded)",
    }
    rule = rules[sys.argv[1]]
    permitted = [line for line in output.splitlines() if re.fullmatch(rule, line)]
    if len(permitted) != 1:
        raise RuntimeError("no unique credential-free receipt")
    print(permitted[0].decode(), flush=True)


if __name__ == "__main__":
    try:
        main()
    except (OSError, RuntimeError, ValueError, KeyError, Fault, ProtocolError, subprocess.SubprocessError) as error:
        print("watchtower_odoo_optin_failed=" + type(error).__name__, file=sys.stderr)
        raise SystemExit(1) from None
