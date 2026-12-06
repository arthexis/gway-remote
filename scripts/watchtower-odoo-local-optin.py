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


def flag_loaded():
    pid = run("systemctl", "show", "-p", "MainPID", "--value", GATEWAY).strip()
    if not re.fullmatch(rb"[1-9][0-9]{0,8}", pid):
        raise RuntimeError("gateway process not active")
    # Exit status only. Never send the process environment or any bearer value.
    result = subprocess.run(("sudo", "-n", "grep", "-zFxq", LIVE_FLAG,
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



def watchtower_verify():
    if pwd.getpwuid(os.geteuid()).pw_name != "ubuntu":
        raise PermissionError("not the existing operator")
    run("systemctl", "is-active", "--quiet", SOCKET)
    logs = admin("journalctl", "--no-pager", "-o", "cat", "-u", "gway-mcp-gateway.service",
                 "--since", "5 minutes ago", "-n", "600")
    count = sum(line == b"watchtower_odoo_local_read=returned" for line in logs.splitlines())
    if not count:
        raise RuntimeError("gateway did not use the local route")
    print(f"watchtower_odoo_local_verified={count}", flush=True)


def main():
    if sys.argv[1:] == ["watchtower-prepare"]:
        return watchtower_prepare(IDENTITY)
    if sys.argv[1:] == ["watchtower-verify"]:
        return watchtower_verify()
    if sys.argv[1:] == ["watchtower-reconcile"]:
        return watchtower_reconcile()
    if (sys.argv[1:] not in (["prepare"], ["verify"], ["reconcile"])
            or pwd.getpwuid(os.geteuid()).pw_name != "arthe"
            or run("hostname", "-s").strip() != b"gway-001"):
        raise PermissionError("unapproved operator or phase")
    prepared = sys.argv[1] == "prepare"
    identity = read_approved_identity() if prepared else None
    # Inputs encrypted in the strict host-key-pinned SSH connection; no
    # password in command arguments, environment, workflow inputs or outputs.
    code = ("IDENTITY = " + repr(identity) + "\n" + Path(__file__).read_text()).encode()
    output = run(*SSH, "/usr/bin/python3 -I - watchtower-" + sys.argv[1], payload=code, timeout=52)
    rules = {
        "prepare": rb"watchtower_odoo_local_prepare=passed",
        "verify": rb"watchtower_odoo_local_verified=[1-9][0-9]{0,2}",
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
