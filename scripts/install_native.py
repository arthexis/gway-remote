"""Build a per-user, self-contained node zipapp from a reviewed checkout."""
import argparse
import base64
import getpass
import hashlib
import http.client
import json
import re
import socket
import sys
import os
from pathlib import Path
import subprocess
import tempfile
import zipfile

def check_root(root):
    # Windows TEMP commonly has an 8.3 alias in a parent directory.
    # Normalize parents while rejecting redirection of the private leaf.
    if root.is_symlink() or root.resolve() != root.parent.resolve() / root.name:
        raise PermissionError("unsafe installation directory")


def uninstall(root):
    check_root(root)
    (root / "node.pyz").unlink(missing_ok=True)


def install(root, data=None):
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    check_root(root)
    if os.name == "nt":
        # Do not interpolate a user-controlled path into PowerShell source.
        powershell = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
        subprocess.run([powershell, "-NoProfile", "-NonInteractive", "-Command", """
            $ErrorActionPreference = 'Stop'
            $sid = [Security.Principal.WindowsIdentity]::GetCurrent().User
            $acl = New-Object Security.AccessControl.DirectorySecurity
            $acl.SetAccessRuleProtection($true, $false)
            $acl.AddAccessRule([Security.AccessControl.FileSystemAccessRule]::new(
                $sid, 'FullControl', 'ContainerInherit,ObjectInherit', 'None', 'Allow'))
            [System.IO.Directory]::SetAccessControl($env:GWAY_INSTALL_ROOT, $acl)
            $actual = [System.IO.Directory]::GetAccessControl($env:GWAY_INSTALL_ROOT)
            $rules = $actual.GetAccessRules($true, $true, [Security.Principal.SecurityIdentifier])
            if (!$actual.AreAccessRulesProtected -or $rules.Count -ne 1 -or
                $rules[0].IdentityReference.Value -ne $sid.Value -or
                $rules[0].AccessControlType -ne 'Allow' -or
                $rules[0].FileSystemRights -ne 'FullControl') {
                throw 'Private directory permissions unavailable'
            }
        """], env=dict(os.environ, GWAY_INSTALL_ROOT=str(root)), timeout=20, check=True)
    target = root / "node.pyz"
    if data is None:
        sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
        from gway_remote.native_package import archive_bytes
        data = archive_bytes()
    with tempfile.TemporaryDirectory(dir=root) as tmp:
        staged = Path(tmp) / target.name
        staged.write_bytes(data)
        with zipfile.ZipFile(staged) as archive:
            if archive.testzip():
                raise ValueError("damaged archive")
        os.replace(staged, target)


class BootstrapError(Exception):
    """Only static diagnostics may be shown to the operator."""


def fetch(secret):
    client = http.client.HTTPSConnection("register.gelectriic.com", timeout=15)
    try:
        client.request("GET", "/v1/bootstrap/" + secret)
        response = client.getresponse()
        if response.status != 200:
            raise BootstrapError("Grant expired, revoked, already consumed or unavailable.")
        raw = response.read(1048577)
        if len(raw) > 1048576:
            raise BootstrapError("Oversized bootstrap response.")
        return json.loads(raw)
    finally:
        client.close()


def local_key():
    binary = Path(os.environ["ProgramFiles"]) / "WireGuard" / "wg.exe"
    result = subprocess.run(
        [binary, "show", "gway", "public-key"], check=True, timeout=5,
        stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
        env={"SystemRoot": os.environ["SystemRoot"]}, text=True)
    return result.stdout.strip()


def bootstrap(root, url):
    match = re.fullmatch(
        r"https://register[.]gelectriic[.]com/v1/bootstrap/([A-Za-z0-9_-]{32,128})#windows=([a-f0-9]{64})",
        url)
    if not match:
        raise BootstrapError("Expected the private Windows bootstrap URL.")
    secret, digest = match.groups()
    reply = fetch(secret)
    if (type(reply) is not dict or reply.get("profile") != "windows-user-v1"
            or reply.get("device") != socket.gethostname().lower()):
        raise BootstrapError("Wrong node or platform.")
    archive = base64.b64decode(reply["archive"], validate=True)
    if hashlib.sha256(archive).hexdigest() != digest:
        raise BootstrapError("Installer digest mismatch.")
    try:
        public = local_key()
    except (OSError, subprocess.SubprocessError):
        raise BootstrapError("Cannot read the existing gway tunnel public key.") from None
    if not public or public != reply["public_key"]:
        raise BootstrapError("Grant belongs to a different tunnel.")
    check_root(root)
    path = root / "identity.json"
    if path.is_symlink():
        raise BootstrapError("Redirected identity file.")
    if path.exists():
        state = json.loads(path.read_bytes())
        if any(state.get(k) != reply[r] for k, r in (
                ("device", "device"), ("public_key", "public_key"), ("server_public_key", "server_key"))):
            raise BootstrapError("Existing identity mismatch.")
        if state.get("registered"):
            raise BootstrapError("Already registered. Use offline reinstall for the same identity.")
    install(root, archive)
    # This launcher is run in isolated mode. Import only after pin verification.
    sys.path.insert(0, str(root / "node.pyz"))
    try:
        from gway_remote.native_node import register
        register(path, reply["device"], public, secret, reply["server_key"])
    finally:
        sys.path.pop(0)


def interactive(root):
    if os.name != "nt" or not sys.flags.isolated or not sys.stdin.isatty():
        raise SystemExit("Use an interactive Windows console with Python -I.")
    import ctypes
    if ctypes.windll.shell32.IsUserAnAdmin():
        raise SystemExit("Use a non-elevated Windows console.")
    try:
        bootstrap(root, getpass.getpass("Private bootstrap URL: "))
    except BootstrapError as exc:
        raise SystemExit(str(exc)) from None
    except (Exception, KeyboardInterrupt):
        raise SystemExit("Bootstrap interrupted or rejected. Check registration status before retrying.") from None
    print("Installed and enrolled. Remote execution remains disabled.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--uninstall", action="store_true")
    mode.add_argument("--bootstrap", action="store_true")
    args = parser.parse_args()
    base = Path(os.environ["LOCALAPPDATA"]) if os.name == "nt" else Path.home() / ".local/share"
    root = base / "GWay Remote"
    if args.bootstrap:
        interactive(root)
    elif args.uninstall:
        uninstall(root)
    else:
        install(root)
        print(ascii(str(root / "node.pyz")))
