"""Adopt the existing public ABB site independently of ordinary deployment."""
import argparse
import fcntl
import hashlib
import os
from pathlib import Path
import re
import runpy
import socket
import subprocess
import tempfile

HERE = Path(__file__).resolve().parent
ROOT = Path("/opt/arthexis")
SITE = Path("/etc/nginx/sites-available/arthexis.com")
LINK = Path("/etc/nginx/sites-enabled/arthexis.com")
PROFILE = Path("/etc/systemd/system/arthexis.service.d/50-public-web.conf")
MARKER = ROOT / ".managed-ingress"
PROFILE_BYTES = (b"[Service]\nEnvironment=ARTHEXIS_PUBLIC_WEB=1\n"
                 b"Environment=ARTHEXIS_RECOVERY_ORIGIN=https://arthexis.com\n"
                 b"EnvironmentFile=-/etc/arthexis/mail.env\nStandardOutput=null\nStandardError=journal\n")


# Reviewed predecessor, excluding blank lines and full-line comments.
LEGACY_SITE = "68340f78b5572d2e1cbe2407c3a5f3728164aa184c65a03d51114a15ad2c77ab"


def replace(path, data):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as output:
        output.write(data)
        output.flush()
        os.fsync(output.fileno())
    try:
        os.chmod(output.name, 0o644)
        os.replace(output.name, path)
    finally:
        Path(output.name).unlink(missing_ok=True)


def reload_site():
    for args in (("/usr/sbin/nginx", "-t"), ("systemctl", "daemon-reload"), ("systemctl", "reload", "nginx")):
        subprocess.run(args, check=True, timeout=30)


def verify():
    for url, status in (("/workbench/login/", "200"), ("/workbench/recovery/", "200"),
                        ("/static/admin/css/base.css", "200"), ("/admin", "404"),
                        ("/admin/", "404"), ("/_public-web-ready/", "404"),
                        ("/manage.py", "404")):
        code = subprocess.check_output([
            "curl", "-q", "--noproxy", "*", "--resolve", "arthexis.com:443:127.0.0.1",
            "--max-time", "5", "-sS", "-o", "/dev/null", "-w", "%{http_code}",
            "https://arthexis.com" + url], text=True, timeout=8)
        if code != status:
            raise RuntimeError("public route acceptance failed: " + url)


def reconcile(source, apply):
    if not LINK.is_symlink() or LINK.resolve(strict=True) != SITE:
        raise RuntimeError("dedicated site link required")
    for path in (PROFILE, SITE):
        if (path.is_symlink() or not path.is_file() or path.stat().st_uid != os.geteuid()
                or path.stat().st_mode & 0o777 != 0o644):
            raise RuntimeError("untrusted input")
    previous = {p: p.read_bytes() for p in (PROFILE, SITE)}
    # Refuse to replace any additional owner settings or change the effective profile.
    lines = [line.strip().replace('"', '') for line in PROFILE.read_text().splitlines()
             if line.strip() and not line.lstrip().startswith('#')]
    if sorted(lines) != sorted(PROFILE_BYTES.decode().splitlines()):
        raise RuntimeError("public profile requires separate review")
    desired = {PROFILE: PROFILE_BYTES, SITE: (HERE / "arthexis.com.conf").read_bytes()}
    normalized = " ".join(" ".join(line.split()) for line in SITE.read_text().splitlines()
                          if line.strip() and not line.lstrip().startswith("#"))
    if previous[SITE] != desired[SITE] and hashlib.sha256(normalized.encode()).hexdigest() != LEGACY_SITE:
        raise RuntimeError("site drift requires separate review")
    managed = MARKER.is_file()
    if MARKER.is_symlink() or (managed and MARKER.read_bytes() != b"v1\n"):
        raise RuntimeError("unrecognized ingress marker")
    if (managed and previous == desired and (source.parent / ".static-ready").is_file()
            and (source / ".public-static/admin/css/base.css").is_file()):
        verify()
        return False
    if not apply:
        return True
    assets = runpy.run_path(str(HERE / "arthexis-activate.py"))
    assets["prepare_assets"](source)
    backup = Path(tempfile.mkdtemp(prefix=".ingress-backup-", dir=ROOT))
    for path, data in previous.items():
        (backup / path.name).write_bytes(data)
    print("backup", backup, "previously managed", managed, flush=True)
    try:
        for path, data in desired.items():
            if previous[path] != data:
                replace(path, data)
        reload_site()
        verify()
        replace(MARKER, b"v1\n")
    except BaseException:
        for path, data in previous.items():
            replace(path, data)
        reload_site()
        raise
    return True


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("revision")
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--check", action="store_true")
    group.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    if (os.geteuid() or socket.gethostname() != "ocpp-abb-1"
            or not re.fullmatch("[a-f0-9]{40}", args.revision)):
        raise SystemExit("exact ABB root and revision required")
    os.umask(0o077)
    with (ROOT / ".activation.lock").open("rb") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        source = ROOT / "releases" / args.revision / "source"
        if ((ROOT / "current").resolve(strict=True) != source
                or (source.parent / ".complete").read_text().strip() != args.revision
                or os.path.lexists(ROOT / ".activation-pending")):
            raise SystemExit("active revision or activation state mismatch")
        changed = reconcile(source, args.apply)
        print("changed" if args.apply else "would change", changed)


if __name__ == "__main__":
    main()
