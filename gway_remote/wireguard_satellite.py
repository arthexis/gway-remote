"""Standalone satellite WireGuard bootstrap. No GWAY classic dependency."""
from __future__ import annotations

import argparse
import base64
import binascii
import getpass
import ipaddress
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
from urllib.error import HTTPError, URLError
from urllib.request import Request, build_opener, HTTPRedirectHandler

DEFAULT_URL = "https://register.gelectriic.com/v1/enroll"
KEY_RE = re.compile(r"^[A-Za-z0-9+/]{43}=$")
DEVICE_RE = re.compile(r"^(?:gway-[0-9]{3,}|[a-z][a-z0-9]*(?:-[a-z0-9]+)+)$")


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, request, fp, code, msg, headers, newurl):
        raise ValueError("enrollment redirects are forbidden")


def _key(value):
    if not isinstance(value, str) or not KEY_RE.fullmatch(value):
        raise ValueError("invalid WireGuard public key")
    if len(base64.b64decode(value, validate=True)) != 32:
        raise ValueError("invalid WireGuard public key")
    return value


def _run(*args, input=None):
    return subprocess.run(args, input=input, capture_output=True, text=True, check=True).stdout.strip()


def _identity(path):
    if path.is_symlink():
        raise ValueError("refusing symlink configuration")
    if path.exists():
        if path.stat().st_mode & 0o077:
            raise PermissionError("existing WireGuard configuration is not private")
        content = path.read_text()
        match = re.search(r"(?m)^PrivateKey\s*=\s*(\S+)\s*$", content)
        if not match:
            raise ValueError("existing configuration lacks private key")
        private = match.group(1)
        return private, _key(_run("wg", "pubkey", input=private + "\n")), content
    pending = path.with_name(path.name + ".pending-key")
    if pending.is_symlink():
        raise ValueError("unsafe pending key")
    if pending.exists():
        if pending.stat().st_mode & 0o077:
            raise PermissionError("pending key is not private")
        private = pending.read_text().strip()
    else:
        private = _run("wg", "genkey")
        _atomic_new(pending, private + "\n")
    return private, _key(_run("wg", "pubkey", input=private + "\n")), None


def _validate_ssh_host_public_key(value):
    """Validate the ED25519 SSH wire key without package imports.

    The bootstrap URL serves this file alone as client.py, outside a package.
    Keep this check self-contained and fail closed on malformed key material.
    """
    if not isinstance(value, str):
        raise ValueError("missing SSH public key")
    parts = value.split()
    if len(parts) != 2 or parts[0] != "ssh-ed25519":
        raise ValueError("SSH host key must be ED25519 without extra fields")
    try:
        raw = base64.b64decode(parts[1], validate=True)
    except (binascii.Error, ValueError) as exc:
        raise ValueError("invalid SSH public key encoding") from exc
    if (len(raw) != 51 or raw[:4] != bytes((0, 0, 0, 11))
            or raw[4:15] != b"ssh-ed25519"
            or raw[15:19] != bytes((0, 0, 0, 32))):
        raise ValueError("invalid SSH ED25519 wire key")
    return "ssh-ed25519 " + parts[1]


def _ssh_host_public_key(path=Path("/etc/ssh/ssh_host_ed25519_key.pub")):
    """Ensure a single ED25519 host key exists, preserving unmanaged identities."""
    private = path.with_suffix("")
    if path.is_symlink() or private.is_symlink() or path.parent.is_symlink():
        raise ValueError("unsafe SSH host key path")
    if path.exists() != private.exists():
        raise ValueError("incomplete existing SSH host identity")
    if not path.exists():
        if not path.parent.is_dir():
            raise ValueError("SSH host key directory unavailable")
        subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "",
                        "-f", str(private)], check=True, timeout=15,
                       capture_output=True, text=True)
    if not path.is_file() or not private.is_file() or private.stat().st_mode & 0o077:
        raise ValueError("unsafe SSH host key permissions")
    # OpenSSH public-key files normally include a comment; transmit only the
    # key type and encoded key so the enrollment contract stays canonical.
    parts = path.read_text().split()
    if len(parts) < 2:
        raise ValueError("invalid SSH public key file")
    return _validate_ssh_host_public_key(" ".join(parts[:2]))


def _enroll(url, device, public, token, *, ssh_host_key=None,
            repair_host_identity=False):
    from urllib.parse import urlsplit
    parsed = urlsplit(url)
    if (parsed.scheme != "https" or parsed.hostname != "register.gelectriic.com"
            or parsed.port not in (None, 443) or parsed.path != "/v1/enroll"
            or parsed.query or parsed.fragment or parsed.username or parsed.password):
        raise ValueError("enrollment must use the approved HTTPS endpoint")
    body = {"device": device, "public_key": public, "token": token}
    if ssh_host_key is not None:
        body["ssh_host_key"] = ssh_host_key
    if repair_host_identity:
        if ssh_host_key is None:
            raise ValueError("host identity repair requires SSH host key")
        body["repair_host_identity"] = True
    payload = json.dumps(body).encode()
    request = Request(url, data=payload, headers={"Content-Type": "application/json"}, method="POST")
    try:
        with build_opener(NoRedirect()).open(request, timeout=20) as response:
            if response.status != 200:
                raise RuntimeError("enrollment rejected")
            data = response.read(4097)
    except (HTTPError, URLError) as exc:
        raise RuntimeError("enrollment unavailable or rejected") from exc
    if len(data) > 4096:
        raise ValueError("oversized enrollment response")
    return json.loads(data)


def _validate(response, device, public, server_key):
    if not isinstance(response, dict) or response.get("device") != device or response.get("public_key") != public:
        raise ValueError("enrollment identity mismatch")
    _key(server_key)
    if response.get("server_public_key") != server_key:
        raise ValueError("Watchtower public key mismatch")
    address = ipaddress.ip_interface(response["address"])
    if address.version != 4 or address.network.prefixlen != 32 or not address.ip.is_private:
        raise ValueError("invalid assigned address")
    endpoint = response.get("server_endpoint")
    if endpoint != "register.gelectriic.com:51820":
        raise ValueError("unexpected WireGuard endpoint")
    gateway = ipaddress.ip_address(response["server_tunnel_ip"])
    if gateway.version != 4 or not gateway.is_private or gateway == address.ip:
        raise ValueError("invalid Watchtower tunnel address")
    return str(address), endpoint, str(gateway)


def _atomic_new(path, content):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd, temp = tempfile.mkstemp(dir=path.parent, prefix=".gway-")
    try:
        with os.fdopen(fd, "w") as handle:
            os.fchmod(handle.fileno(), 0o600)
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        if path.exists() or path.is_symlink():
            raise FileExistsError("existing WireGuard configuration must not be replaced")
        os.link(temp, path)
    finally:
        Path(temp).unlink(missing_ok=True)



# Shared by the standalone HTTPS bootstrap client and the Ansible resolver.
# Never treat an MCP request as an installation identity selector.
EXECUTOR_POLICY = Path("/etc/gway-remote/executor-identity.json")
EXECUTOR_NAME = re.compile(r"^[a-z_][a-z0-9_-]*$")


def _existing_executor(name):
    import pwd
    if type(name) is not str or not EXECUTOR_NAME.fullmatch(name):
        raise ValueError("invalid executor account")
    try:
        account = pwd.getpwnam(name)
    except KeyError as exc:
        raise ValueError("executor account not found") from exc
    if account.pw_uid == 0 or account.pw_name != name or name == "gway-relay":
        raise ValueError("root, transport or ambiguous executor account")
    return name


def sudo_install_user(environ=None):
    import pwd
    env = os.environ if environ is None else environ
    name, uid = env.get("SUDO_USER"), env.get("SUDO_UID")
    if name is None and uid is None:
        return None
    if not name or not isinstance(uid, str) or not uid.isascii() or not uid.isdecimal():
        raise ValueError("incomplete sudo origin")
    _existing_executor(name)
    try:
        account = pwd.getpwuid(int(uid))
    except KeyError as exc:
        raise ValueError("sudo UID unknown") from exc
    if account.pw_uid == 0 or account.pw_name != name:
        raise ValueError("sudo installer mismatch")
    return name


def read_executor_policy(path=EXECUTOR_POLICY):
    import stat
    path = Path(path)
    try:
        directory_stat = path.parent.lstat()
    except FileNotFoundError:
        return None
    if (not stat.S_ISDIR(directory_stat.st_mode) or directory_stat.st_uid != 0
            or directory_stat.st_mode & 0o022):
        raise PermissionError("unsafe executor policy directory")
    parent_fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        try:
            fd = os.open(path.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent_fd)
        except FileNotFoundError:
            return None
        try:
            info = os.fstat(fd)
            if (not stat.S_ISREG(info.st_mode) or info.st_uid != 0
                    or info.st_mode & 0o022):
                raise PermissionError("unsafe executor identity policy")
            with os.fdopen(fd, "rb", closefd=False) as stream:
                raw = stream.read(1025)
            if len(raw) > 1024:
                raise ValueError("oversized executor policy")
            data = json.loads(raw)
            if type(data) is not dict or set(data) != {"user"}:
                raise ValueError("invalid executor identity policy")
            return _existing_executor(data["user"])
        finally:
            os.close(fd)
    finally:
        os.close(parent_fd)


def select_executor_user(installer, override=None, *, existing=None, legacy=False):
    """Existing identities win. Explicit override is only for new provisioning."""
    override = None if override in (None, "") else _existing_executor(override)
    if existing is not None:
        existing = _existing_executor(existing)
        if override is not None and override != existing:
            raise PermissionError("executor migration requires separate approval")
        return existing
    if legacy:
        if override is not None and override != "gway-exec":
            raise PermissionError("legacy executor migration requires separate approval")
        return _existing_executor("gway-exec")
    if override is not None:
        return override
    if not installer:
        raise ValueError("root-only bootstrap requires explicit executor user")
    return _existing_executor(installer)


def require_unbound_executor_selection(user, *, root, legacy, operator_state_parent):
    """Refuse to invent a new binding when an existing receipt may be orphaned."""
    installed = any(os.path.lexists(root / name) for name in (
        "gway_remote", ".gway_remote.legacy-before-archive", ".package-releases",
        ".executor-update.json",
    ))
    with os.scandir(operator_state_parent) as entries:
        orphaned_operator = any(entry.name.startswith("gway-remote-exec-") for entry in entries)
    if orphaned_operator or (installed and not legacy) or (legacy and user != "gway-exec"):
        raise PermissionError("unbound existing receiver requires explicit identity review")


def resolve_executor_user(installer=None, override=None, *,
                          policy=EXECUTOR_POLICY,
                          legacy_state=Path("/var/lib/gway-exec"),
                          legacy_relay=Path("/etc/ssh/sshd_config.d/40-gway-exec-relay.conf"),
                          legacy_sudo=Path("/etc/sudoers.d/gway-exec-relay"),
                          install_root=Path("/opt/gway-remote"),
                          operator_state_parent=Path("/var/lib")):
    old = read_executor_policy(policy)
    legacy = any(os.path.lexists(path) for path in (legacy_state, legacy_relay, legacy_sudo))
    selected = select_executor_user(installer, override, existing=old,
                                    legacy=old is None and legacy)
    if old is None:
        require_unbound_executor_selection(selected, root=install_root, legacy=legacy,
                                           operator_state_parent=operator_state_parent)
    return selected

def persist_executor_user(user, *, policy=EXECUTOR_POLICY):
    """Bootstrap records only new root-owned policies; never performs a cutover."""
    import stat
    if os.geteuid() != 0:
        raise PermissionError("root required")
    user = _existing_executor(user)
    path = Path(policy)
    created_parent = False
    if not path.parent.exists():
        path.parent.mkdir(mode=0o755)
        created_parent = True
    info = path.parent.lstat()
    if (not stat.S_ISDIR(info.st_mode) or info.st_uid != 0
            or info.st_mode & 0o022):
        raise PermissionError("unsafe executor policy directory")
    if created_parent:
        path.parent.chmod(0o755)
    value = (json.dumps({"user": user}, separators=(",", ":")) + "\n").encode()
    try:
        fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o644)
    except FileExistsError:
        if read_executor_policy(path) != user:
            raise PermissionError("identity changes require separate migration")
        return False
    with os.fdopen(fd, "wb") as stream:
        # The policy is a non-secret account name, not a bearer. The executor
        # must be able to read it even when the bootstrap uses umask 077.
        os.fchmod(stream.fileno(), 0o644)
        stream.write(value)
        stream.flush()
        os.fsync(stream.fileno())
    return True


def _managed_config(device, private, server_key, address, endpoint, gateway):
    return (f"# GWAY Remote Device = {device}\n[Interface]\nAddress = {address}\nPrivateKey = {private}\n\n"
            f"[Peer]\nPublicKey = {server_key}\nEndpoint = {endpoint}\n"
            f"AllowedIPs = {gateway}/32\nPersistentKeepalive = 25\n")


def _validate_existing_managed(content, device, private, public, server_key):
    """Only replace the exact configuration produced by this client."""
    match = re.fullmatch(
        r"# GWAY Remote Device = [^\n]+\n\[Interface\]\nAddress = ([^\n]+)\n"
        r"PrivateKey = [^\n]+\n\n\[Peer\]\nPublicKey = [^\n]+\n"
        r"Endpoint = ([^\n]+)\nAllowedIPs = ([^\n]+)/32\nPersistentKeepalive = 25\n",
        content,
    )
    if not match:
        raise ValueError("existing tunnel differs; refusing replacement")
    address, endpoint, gateway = _validate(
        {"device": device, "public_key": public, "server_public_key": server_key,
         "address": match[1], "server_endpoint": match[2], "server_tunnel_ip": match[3]},
        device, public, server_key)
    if content != _managed_config(device, private, server_key, address, endpoint, gateway):
        raise ValueError("existing tunnel differs; refusing replacement")


def _replace_managed(path, expected, desired):
    """Atomic private file replacement, refusing a changed or unsafe source."""
    import stat
    info = path.lstat()
    if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid()
            or stat.S_IMODE(info.st_mode) != 0o600 or path.read_text() != expected):
        raise PermissionError("managed configuration changed")
    fd, temp = tempfile.mkstemp(dir=path.parent, prefix=".gway-")
    try:
        with os.fdopen(fd, "w") as handle:
            os.fchmod(handle.fileno(), 0o600)
            handle.write(desired)
            handle.flush()
            os.fsync(handle.fileno())
        # Reading the file may itself update atime. Compare identity and
        # mutation metadata, excluding access time, then verify content.
        current = path.lstat()
        if ((current.st_dev, current.st_ino, current.st_mode, current.st_uid,
             current.st_gid, current.st_size, current.st_mtime_ns, current.st_ctime_ns)
            != (info.st_dev, info.st_ino, info.st_mode, info.st_uid,
                info.st_gid, info.st_size, info.st_mtime_ns, info.st_ctime_ns)
                or path.read_text() != expected):
            raise PermissionError("managed configuration changed")
        os.replace(temp, path)
        directory = os.open(path.parent, os.O_DIRECTORY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    finally:
        Path(temp).unlink(missing_ok=True)


def _check_active_identity(public):
    if _run("wg", "show", "gway", "public-key") != public:
        raise ValueError("active gway interface identity mismatch")


def _existing_ssh_host_public_key():
    path = Path("/etc/ssh/ssh_host_ed25519_key.pub")
    if not path.is_file() or not path.with_suffix("").is_file():
        raise ValueError("existing SSH host identity required")
    return _ssh_host_public_key(path)


def bootstrap(device, server_key, token, *, config=Path("/etc/wireguard/gway.conf"),
              url=DEFAULT_URL, repair_host_identity=False, managed_enrollment=False):
    if os.geteuid() != 0:
        raise PermissionError("bootstrap requires root")
    if not DEVICE_RE.fullmatch(device):
        raise ValueError("invalid device name")
    server_key = _key(server_key)
    if Path("/sys/class/net/gway").exists() and not config.exists():
        raise ValueError("existing active gway interface; refusing ownership")
    if managed_enrollment and repair_host_identity:
        raise ValueError("managed enrollment cannot repair host identity")
    private, public, existing = _identity(config)
    if managed_enrollment and existing is not None:
        _validate_existing_managed(existing, device, private, public, server_key)
        if Path("/sys/class/net/gway").exists():
            _check_active_identity(public)
        response = _enroll(url, device, public, token, ssh_host_key=_existing_ssh_host_public_key())
        address, endpoint, gateway = _validate(response, device, public, server_key)
        desired = _managed_config(device, private, server_key, address, endpoint, gateway)
        changed = desired != existing
        if changed:
            _replace_managed(config, existing, desired)
        try:
            if changed:
                _run("systemctl", "restart", "wg-quick@gway.service")
            _run("systemctl", "enable", "--now", "wg-quick@gway.service")
            _check_active_identity(public)
        except (OSError, ValueError, RuntimeError, subprocess.SubprocessError):
            if changed:
                _replace_managed(config, desired, existing)
                _run("systemctl", "restart", "wg-quick@gway.service")
            raise
        return {"device": device, "configured": True, "reused": True, "reenrolled": True}
    if existing is not None:
        managed = f"# GWAY Remote Device = {device}" in existing
        if f"PublicKey = {server_key}" not in existing or (not managed and not repair_host_identity):
            raise ValueError("existing tunnel differs; refusing replacement")
        _run("systemctl", "enable", "--now", "wg-quick@gway.service")
        if _run("wg", "show", "gway", "public-key") != public:
            raise ValueError("active gway interface identity mismatch")
        if not repair_host_identity:
            return {"device": device, "configured": True, "reused": True}
        response = _enroll(url, device, public, token,
                           ssh_host_key=_ssh_host_public_key(),
                           repair_host_identity=True)
        _validate(response, device, public, server_key)
        if response.get("repaired") is not True:
            raise ValueError("host identity repair rejected")
        return {"device": device, "configured": True, "reused": True,
                "host_identity_repaired": True}
    response = _enroll(url, device, public, token, ssh_host_key=_ssh_host_public_key())
    address, endpoint, gateway = _validate(response, device, public, server_key)
    config_text = (f"# GWAY Remote Device = {device}\n[Interface]\nAddress = {address}\nPrivateKey = {private}\n\n"
                   f"[Peer]\nPublicKey = {server_key}\nEndpoint = {endpoint}\n"
                   f"AllowedIPs = {gateway}/32\nPersistentKeepalive = 25\n")
    _atomic_new(config, config_text)
    config.with_name(config.name + ".pending-key").unlink(missing_ok=True)
    _run("systemctl", "enable", "--now", "wg-quick@gway.service")
    if _run("wg", "show", "gway", "public-key") != public:
        raise ValueError("active gway interface identity mismatch")
    return {"device": device, "configured": True, "reused": False}


def legacy_executor_needed(selected, device):
    """Preserve legacy/rollback state and the 001-only isolated reader."""
    import pwd
    try:
        pwd.getpwnam("gway-exec")
    except KeyError:
        if os.path.lexists("/var/lib/gway-exec"):
            raise PermissionError("legacy storage without its account requires review")
        return selected == "gway-exec" or device == "gway-001"
    return True


def prepare_dormant_executor(*, run=subprocess.run,
                              state=Path("/var/lib/gway-exec")):
    """Standard bootstrap prerequisite; never grants remote execution access.

    Uses only tools already present on Debian/Raspberry Pi OS. Watchtower's
    enrollment ledger and future execution authorization remain separate.
    """
    import grp
    import pwd
    import stat

    if os.geteuid() != 0:
        raise PermissionError("executor preparation requires root")
    if str(state) != "/var/lib/gway-exec":
        raise ValueError("executor state directory is fixed")
    name = "gway-exec"
    try:
        group = grp.getgrnam(name)
    except KeyError:
        run(["groupadd", "--system", name], check=True, timeout=15)
        group = grp.getgrnam(name)
    try:
        account = pwd.getpwnam(name)
    except KeyError:
        run(["useradd", "--system", "--gid", name, "--no-create-home",
             "--home-dir", str(state), "--shell", "/usr/sbin/nologin",
             name], check=True, timeout=15)
        account = pwd.getpwnam(name)
    if (account.pw_gid != group.gr_gid or
            account.pw_shell != "/usr/sbin/nologin" or
            account.pw_dir != str(state) or
            account.pw_uid == 0 or
            any(name in g.gr_mem for g in grp.getgrall())):
        raise PermissionError("executor identity has unexpected privileges")
    # Lock local password; user systemd can still start approved local jobs.
    run(["usermod", "--lock", name], check=True, timeout=15)
    if state.is_symlink():
        raise PermissionError("unsafe executor state symlink")
    if not state.exists():
        state.mkdir(mode=0o700)
        os.chown(state, account.pw_uid, group.gr_gid)
    info = state.lstat()
    if (not stat.S_ISDIR(info.st_mode) or info.st_uid != account.pw_uid
            or info.st_gid != group.gr_gid):
        raise PermissionError("unsafe or foreign executor state")
    os.chmod(state, 0o700)
    if not Path("/var/lib/systemd/linger/gway-exec").exists():
        run(["loginctl", "enable-linger", name], check=True, timeout=15)
    return {"executor_prepared": True, "execution_enabled": False}


class CollectorStageError(RuntimeError):
    """Fixed operational category, independent of command and response text."""

    def __init__(self, category):
        super().__init__("Collector stage failed")
        self.category = category


def _collector_checked(category, operation, *args, **kwargs):
    """Report only the failed stage, never the underlying command output."""
    try:
        return operation(*args, **kwargs)
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError):
        raise CollectorStageError(category) from None


def _bootstrap_failure_category(stage, exc):
    """Return a bounded operational diagnostic, never exception text or secrets.

    The downloaded bootstrap client is standalone; keep classification local.
    A failure category suggests where to inspect, not which identity to change.
    """
    if isinstance(exc, CollectorStageError):
        if exc.category in {
            "collector_host_proof", "collector_relay", "collector_forwarder_readiness",
            "collector_forwarder_service", "managed_completion_host_proof",
        }:
            return exc.category
        return "collector_provisioning"
    if isinstance(exc, subprocess.CalledProcessError):
        return "local_command"
    if isinstance(exc, (PermissionError, FileExistsError)):
        return "local_permissions_or_conflict"
    if stage == "invitation":
        return "invitation"
    if stage == "executor":
        return "executor_provisioning"
    if stage == "collector":
        if isinstance(exc, HTTPError):
            return {403: "collector_rejected", 404: "collector_session_unavailable"}.get(exc.code, "collector_http_error")
        if isinstance(exc, (URLError, TimeoutError)):
            return "collector_transport"
        return "collector_provisioning"
    if stage == "managed_completion":
        if isinstance(exc, HTTPError):
            return {403: "managed_completion_rejected", 400: "managed_completion_invalid_request", 404: "managed_completion_unavailable"}.get(exc.code, "managed_completion_http_error")
        if isinstance(exc, (URLError, TimeoutError)):
            return "managed_completion_transport"
        return "managed_completion"
    if stage == "tunnel":
        if isinstance(exc, (HTTPError, URLError)):
            return "enrollment_transport"
        if isinstance(exc, RuntimeError):
            return "enrollment_or_service"
        return "tunnel_identity_or_config"
    return "bootstrap"


def _collector_signature(device, token, public, *, completion=False):
    import stat
    key = Path("/etc/ssh/ssh_host_ed25519_key")
    info = key.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o077:
        raise PermissionError("existing private host key required")
    namespace = "gway-collector-bootstrap-v1"
    message = (namespace + ("-complete" if completion else "") + "\n" + token + "\n" + device + "\n" + public + "\n").encode("ascii")
    signed = subprocess.run(
        ["ssh-keygen", "-Y", "sign", "-f", str(key), "-n", namespace],
        input=message, capture_output=True, check=True, timeout=10,
    ).stdout.decode("ascii")
    return signed


def provision_collector(device, token, relay_checkout, revision):
    """Converge the explicitly authorized relay and Reports, never enroll."""
    import grp
    import stat
    if os.geteuid() != 0 or device not in ("gway-003", "gway-006") or _run("hostname", "-s") != device:
        raise PermissionError("Collector provisioning requires the intended root console")
    config = Path("/etc/wireguard/gway.conf")
    info = config.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o077:
        raise PermissionError("unsafe existing tunnel")
    _, public, existing = _identity(config)
    if (existing is None or f"# GWAY Remote Device = {device}" not in existing.splitlines()
            or _run("wg", "show", "gway", "public-key") != public):
        raise ValueError("existing active tunnel required")
    signed = _collector_checked("collector_host_proof", _collector_signature, device, token, public)
    body = json.dumps({"device": device, "public_key": public, "signature": signed}).encode()
    request = Request("https://register.gelectriic.com/v1/bootstrap/" + token + "/collector",
                      data=body, headers={"Content-Type": "application/json"}, method="POST")
    with build_opener(NoRedirect()).open(request, timeout=20) as response:
        if response.status != 200:
            raise RuntimeError("Collector provisioning rejected")
        raw = response.read(4097)
    if len(raw) > 4096:
        raise ValueError("invalid Collector response")
    data = json.loads(raw)
    endpoint = "https://collector.gelectriic.com/api/replication"
    if (not isinstance(data, dict) or set(data) != {"source_id", "endpoint", "token", "relay_public_key"}
            or data["source_id"] != device or data["endpoint"] != endpoint
            or not isinstance(data["token"], str) or not re.fullmatch(r"[A-Za-z0-9_-]{32,128}", data["token"])):
        raise ValueError("invalid Collector response")
    relay_key = _validate_ssh_host_public_key(data["relay_public_key"])
    # The local selected operator already owns the normal sudo installation
    # path. Reuse the reviewed role checkout as that operator, never expose
    # the Collector credential to Ansible or change the executor identity.
    operator = read_executor_policy()
    if not operator or not re.fullmatch(r"[0-9a-f]{40}", revision):
        raise PermissionError("existing executor and reviewed relay source required")
    checkout = Path(relay_checkout)
    if not checkout.is_absolute() or not checkout.is_dir():
        raise ValueError("missing reviewed relay checkout")
    variables = json.dumps({"satellite_node": device, "gway_remote_exec_run_user": operator,
                            "gway_exec_relay_public_key": relay_key})
    actual = _run("runuser", "-u", operator, "--", "git", "-C", str(checkout), "rev-parse", "--verify", "HEAD")
    if actual != revision:
        raise ValueError("relay source revision mismatch")
    _collector_checked("collector_relay", subprocess.run,
                       ["runuser", "-u", operator, "--", "ansible-playbook", "-i", "localhost,",
                        str(checkout / "ansible/playbooks/satellite-managed-relay.yml"),
                        "-e", variables], cwd=str(checkout), check=True, timeout=180,
                       capture_output=True)
    path = Path("/etc/ocpp-reports/forwarder.toml")
    gid = grp.getgrnam("ocpp").gr_gid
    parent = path.parent.lstat()
    # The existing Reports installer uses root:ocpp 2770. Trust only
    # that exact owner group and refuse any world-writable directory.
    if (not stat.S_ISDIR(parent.st_mode) or parent.st_uid != 0
            or parent.st_gid != gid or parent.st_mode & 0o007
            or stat.S_IMODE(parent.st_mode) not in (0o2750, 0o2770, 0o750, 0o770)):
        raise PermissionError("unsafe Reports configuration directory")
    doc = ("[forwarder]\nsource_id = " + json.dumps(device) + "\nendpoint = " +
           json.dumps(endpoint) + "\ntoken = " + json.dumps(data["token"]) + "\n").encode()
    if os.path.lexists(path):
        info = path.lstat()
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or info.st_gid != gid
                or stat.S_IMODE(info.st_mode) != 0o640 or path.read_bytes() != doc):
            raise PermissionError("existing forwarder configuration differs; explicit review required")
    else:
        fd, temp = tempfile.mkstemp(prefix=".forwarder-", dir=path.parent)
        try:
            with os.fdopen(fd, "wb") as handle:
                os.fchown(handle.fileno(), 0, gid)
                os.fchmod(handle.fileno(), 0o640)
                handle.write(doc)
                handle.flush()
                os.fsync(handle.fileno())
            os.link(temp, path)  # Never overwrite an existing credential.
            directory = os.open(path.parent, os.O_DIRECTORY)
            try:
                os.fsync(directory)
            finally:
                os.close(directory)
        finally:
            Path(temp).unlink(missing_ok=True)
    # Existing canonical readiness command performs verified HTTPS and no writes.
    _collector_checked("collector_forwarder_readiness", subprocess.run,
                       ["runuser", "-u", "ocpp-reports", "--", "ocpp-reports",
                        "forwarder", "check", "--remote", "--json"],
                       check=True, timeout=30, capture_output=True)
    _collector_checked("collector_forwarder_service", subprocess.run,
                       ["systemctl", "enable", "--now", "ocpp-reports-forwarder.service"],
                       check=True, timeout=60, capture_output=True)
    _collector_checked("collector_forwarder_service", subprocess.run,
                       ["systemctl", "is-active", "--quiet", "ocpp-reports-forwarder.service"],
                       check=True, timeout=30, capture_output=True)
    print("Reports forwarder active; replication verification remains separate.")
    # The signature is purpose-separated from credential retrieval. Only this
    # completion, after relay convergence and readiness, can admit management.
    return public


def verify_existing_tunnel(device, expected_public_key):
    """Read-only preflight. Never generate a key, write a config or start a tunnel."""
    import stat
    if (os.geteuid() != 0 or not re.fullmatch(r"gway-[0-9]{3,}", device)
            or device == "gway-001" or _run("hostname", "-s") != device):
        raise PermissionError("intended root console required")
    info = Path("/etc/wireguard/gway.conf").lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o077:
        raise PermissionError("unsafe existing tunnel")
    public = _key(_run("wg", "show", "gway", "public-key"))
    if expected_public_key is not None and public != _key(expected_public_key):
        raise PermissionError("existing WireGuard identity mismatch")
    return public


def complete_remote_only(device, token, revision, *, existing_connectivity=False):
    """Sign completion using the existing local identity, without Collector access."""
    import stat
    if (os.geteuid() != 0 or not re.fullmatch(r"gway-[0-9]{3,}", device)
            or device == "gway-001" or _run("hostname", "-s") != device
            or not re.fullmatch(r"[0-9a-f]{40}", revision)):
        raise PermissionError("intended root console and reviewed revision required")
    if existing_connectivity:
        public = verify_existing_tunnel(device, None)
    else:
        config = Path("/etc/wireguard/gway.conf")
        info = config.lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o077:
            raise PermissionError("unsafe existing tunnel")
        _, public, existing = _identity(config)
        if (existing is None or f"# GWAY Remote Device = {device}" not in existing.splitlines()
                or _run("wg", "show", "gway", "public-key") != public):
            raise ValueError("existing active tunnel required")
    key = Path("/etc/ssh/ssh_host_ed25519_key")
    info = key.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o077:
        raise PermissionError("existing private host key required")
    import hashlib
    client_sha256 = hashlib.sha256(Path(__file__).read_bytes()).hexdigest()
    namespace = "gway-remote-only-bootstrap-v1"
    profile = "remote-only-existing-v1" if existing_connectivity else "remote-only-v1"
    message = ("\n".join((namespace + "-complete", profile, revision, client_sha256,
                         token, device, public)) + "\n").encode("ascii")
    signed = subprocess.run(
        ["ssh-keygen", "-Y", "sign", "-f", str(key), "-n", namespace],
        input=message, capture_output=True, check=True, timeout=10,
    ).stdout.decode("ascii")
    body = json.dumps({"device": device, "public_key": public, "profile": profile,
                       "signature": signed}).encode()
    request = Request("https://register.gelectriic.com/v1/bootstrap/" + token + "/complete",
                      data=body, headers={"Content-Type": "application/json"}, method="POST")
    with build_opener(NoRedirect()).open(request, timeout=60) as response:
        raw = response.read(1025)
        expected = {"complete": True, "profile": profile, "installer_revision": revision,
                    "client_sha256": client_sha256, "wireguard_enrolled": True,
                    "runtime_configured": True, "transport_verified": True,
                    "execution_eligibility": "eligible", "execution_terminal": "unverified"}
        if response.status != 200 or len(raw) > 1024 or json.loads(raw) != expected:
            raise RuntimeError("managed bootstrap completion rejected")
    if existing_connectivity:
        print("Existing WireGuard verified; local installation receipt accepted; authorization unchanged.")
    else:
        print("WireGuard enrolled; local runtime configured; restricted management transport verified; "
              "execution eligibility admitted; terminal execution not yet verified.")


def complete_managed_bootstrap(device, token, profile, public):
    signed = _collector_checked("managed_completion_host_proof", _collector_signature,
                                device, token, public, completion=True)
    body = json.dumps({"device": device, "public_key": public, "profile": profile,
                       "signature": signed}).encode()
    request = Request("https://register.gelectriic.com/v1/bootstrap/" + token + "/complete",
                      data=body, headers={"Content-Type": "application/json"}, method="POST")
    with build_opener(NoRedirect()).open(request, timeout=60) as response:
        if response.status != 200 or json.loads(response.read(1025)) != {"complete": True}:
            raise RuntimeError("managed bootstrap completion rejected")
    print("Restricted management transport verified; execution eligibility admitted.")



def main(argv=None):
    parser = argparse.ArgumentParser(description="Standalone GWAY Remote WireGuard satellite client")
    sub = parser.add_subparsers(dest="action", required=True)
    boot = sub.add_parser("bootstrap")
    boot.add_argument("--device", required=True)
    boot.add_argument("--server-public-key", required=True, help="Watchtower WireGuard public key, verified out of band")
    boot.add_argument("--token-file", type=Path)
    boot.add_argument("--url", default=DEFAULT_URL)
    boot.add_argument("--repair", dest="repair_host_identity", action="store_true",
                      help="attest an existing matching tunnel without changing it")
    boot.add_argument("--managed-enrollment", action="store_true",
                      help="bind the full managed recipe to its fresh enrollment")
    boot.add_argument("--executor-user", help="existing non-root user (only during initial provisioning)")
    collector = sub.add_parser("collector")
    collector.add_argument("--device", required=True)
    collector.add_argument("--token-file", type=Path, required=True)
    collector.add_argument("--relay-checkout", required=True)
    collector.add_argument("--revision", required=True)
    collector.add_argument("--profile", choices=("ocpp-satellite-v2", "ocpp-satellite-v3", "ocpp-satellite-v4", "ocpp-satellite-v5", "ocpp-satellite-collector-v1", "ocpp-satellite-collector-v2"), required=True)
    remote = sub.add_parser("remote-only-complete")
    remote.add_argument("--device", required=True)
    remote.add_argument("--token-file", type=Path, required=True)
    remote.add_argument("--revision", required=True)
    remote.add_argument("--existing-connectivity", action="store_true")
    existing = sub.add_parser("verify-existing")
    existing.add_argument("--device", required=True)
    existing.add_argument("--expected-public-key", required=True)
    status = sub.add_parser("status")
    status.add_argument("--config", type=Path, default=Path("/etc/wireguard/gway.conf"))
    args = parser.parse_args(argv)
    try:
        if args.action == "status":
            print(json.dumps({"configured": args.config.is_file(), "interface": "gway"}))
        elif args.action == "verify-existing":
            verify_existing_tunnel(args.device, args.expected_public_key)
        else:
            if args.token_file:
                if args.token_file.stat().st_mode & 0o077:
                    raise PermissionError("invitation file must be private")
                token = args.token_file.read_text().strip()
            else:
                token = getpass.getpass("Watchtower invitation token: ")
            if not re.fullmatch(r"[A-Za-z0-9_-]{32,128}", token):
                raise ValueError("invalid invitation")
            if args.action == "remote-only-complete":
                stage = "managed_completion"
                complete_remote_only(args.device, token, args.revision, existing_connectivity=args.existing_connectivity)
                return
            if args.action == "collector":
                stage = "collector"
                public = provision_collector(args.device, token, args.relay_checkout, args.revision)
                stage = "managed_completion"
                complete_managed_bootstrap(args.device, token, args.profile, public)
                return
            # A repair URL has its own server-side purpose and preserves the
            # existing tunnel. Do not gate it on executor account comparisons.
            # Fresh enrollment still resolves a safe non-root installer before
            # touching WireGuard; an identity migration is never implicit.
            selected = None
            if not args.repair_host_identity:
                stage = "executor"
                selected = resolve_executor_user(sudo_install_user(), args.executor_user)
            stage = "tunnel"
            result = bootstrap(args.device, args.server_public_key, token,
                               url=args.url,
                               repair_host_identity=args.repair_host_identity,
                               managed_enrollment=args.managed_enrollment)
            if not args.repair_host_identity:
                stage = "executor"
                persist_executor_user(selected)
                if legacy_executor_needed(selected, args.device):
                    result.update(prepare_dormant_executor())
                else:
                    # Ordinary Ansible prepares the selected operator manager
                    # and private ledger. Enrollment itself grants no execution.
                    result.update(executor_prepared=False, execution_enabled=False)
            print(json.dumps(result))
    except (OSError, ValueError, RuntimeError, subprocess.CalledProcessError) as exc:
        category = _bootstrap_failure_category(locals().get("stage", "invitation"), exc)
        parser.exit(1, "wire bootstrap failed: " + category + "\n")


if __name__ == "__main__":
    main()
