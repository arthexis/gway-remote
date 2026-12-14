#!/usr/bin/env python3
"""Console-only recovery for the already enrolled gway-003 satellite.

No enrollment API, token, completion acknowledgement, peer rotation, or
authorization grant. Run only from a reviewed, clean recovery checkout.
"""
import os
from pathlib import Path
import platform
import pwd
import shutil
import socket
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from gway_remote.bootstrap_script import SATELLITE_PROFILE_V2, satellite_install_script
from gway_remote.wireguard_satellite import read_executor_policy, sudo_install_user


def recover():
    if (os.geteuid() != 0 or socket.gethostname().split(".")[0] != "gway-003"
            or platform.machine() != "aarch64"
            or not Path("/sys/class/net/eth0").exists()
            or Path("/etc/gway-remote/watchtower.json").exists()
            or Path("/etc/systemd/system/gway-remote-watchtower.service").exists()):
        raise PermissionError("requires local gway-003 console")
    operator = read_executor_policy()
    if not operator or sudo_install_user() != operator:
        raise PermissionError("use sudo from the original enrolled operator account")
    config = Path("/etc/wireguard/gway.conf")
    info = config.lstat()
    import stat
    if not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o077:
        raise PermissionError("unsafe WireGuard configuration")
    if "# GWAY Remote Device = gway-003" not in config.read_text().splitlines():
        raise PermissionError("existing managed gway-003 tunnel required")
    subprocess.run(["systemctl", "is-active", "--quiet", "wg-quick@gway.service"], check=True)
    # No network enrollment request; compare the active public identity and
    # locally derived public identity without emitting private key material.
    from gway_remote.wireguard_satellite import _identity
    _, public, existing = _identity(config)
    active = subprocess.run(["wg", "show", "gway", "public-key"], check=True,
                            capture_output=True, text=True).stdout.strip()
    if existing is None or public != active:
        raise PermissionError("active tunnel identity mismatch")
    root = Path(tempfile.mkdtemp(prefix="gway-003-recovery-", dir="/tmp"))
    try:
        root.chmod(0o711)
        source = root / "source"
        source.mkdir(mode=0o700)
        account = pwd.getpwnam(operator)
        os.chown(source, account.pw_uid, account.pw_gid)
        subprocess.run(["runuser", "-u", operator, "--", "/bin/sh", "-c",
                        satellite_install_script(SATELLITE_PROFILE_V2),
                        "satellite-install", str(source)], check=True)
    finally:
        shutil.rmtree(root)
    print("Local satellite recovery completed; independent field verification required.")


if __name__ == "__main__":
    try:
        recover()
    except (OSError, ValueError, RuntimeError, subprocess.CalledProcessError) as exc:
        # Never print private key data, environment, or subprocess arguments.
        sys.exit("Satellite recovery stopped: " + type(exc).__name__)
