"""Manual ABB-only attachment of a byte-pinned public browser engine."""
import hashlib
import os
import signal
import socket
import stat
import subprocess
import sys
import tempfile
import time
import zipfile
from pathlib import Path

APP = "a0690ea38ad3c5beb0e009fd43e41fef57939cf4"
REV = "c68889f4d4f508620cafb597a6993f586877e202"
SHA = "f4d446ff88c3ebffcd30a072f71109d1bb71b8db87b54b3f0987b8f551422d74"
SIZE = 39136689
BASE = Path("/opt/arthexis")
ZIP = BASE / f"intercaller-{REV}.zip"
URL = f"https://github.com/arthexis/intercaller/releases/download/wasm-{REV}/{ZIP.name}"
DROP = Path("/etc/systemd/system/arthexis.service.d/60-intercaller.conf")
ENGINE = f"/intercal/{REV}/site/engine.mjs"
REQUIRED = {"site/worker.mjs", "site/ick.wasm", "site/vendor/browsercc/clang.wasm",
            "site/vendor/browsercc/lld.wasm", "site/sbom.cdx.json",
            "intercaller-wasm-source.tar.gz", "SHA256SUMS"}


def require(ok):
    if not ok:
        raise RuntimeError("Intercaller admission failed")


def verify(stream):
    stream.seek(0, os.SEEK_END)
    require(stream.tell() == SIZE)
    stream.seek(0)
    require(hashlib.sha256(stream.read()).hexdigest() == SHA)
    stream.seek(0)
    with zipfile.ZipFile(stream) as archive:
        entries = archive.infolist()
        require(0 < len(entries) <= 128)
        require(sum(item.file_size for item in entries) <= 128 * 1024 * 1024)
        names = set()
        for item in entries:
            name = item.filename
            require(item.orig_filename == name and name not in names and name.isascii())
            require(not any(c in name for c in "\\:") and name.isprintable())
            require(not set(name.split("/")) & {"", ".", ".."})
            require(stat.S_ISREG(item.external_attr >> 16) and not item.flag_bits & 1)
            require(item.compress_type in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED))
            names.add(name)
        require(REQUIRED <= names and archive.testzip() is None)


def trusted(path, directory=False):
    metadata = path.lstat()
    require(metadata.st_uid == 0 and metadata.st_gid == 0)
    if directory:
        require(stat.S_ISDIR(metadata.st_mode) and not metadata.st_mode & 0o022)
    else:
        require(stat.S_ISREG(metadata.st_mode) and stat.S_IMODE(metadata.st_mode) == 0o444)


def stage(path, write):
    """Publish only verified bytes, without replacing an existing directory entry."""
    with tempfile.NamedTemporaryFile(dir=path.parent) as tmp:
        write(tmp)
        tmp.flush()
        os.fchmod(tmp.fileno(), 0o444)
        os.fsync(tmp.fileno())
        os.link(tmp.name, path)


def download(stream):
    subprocess.run(["/usr/bin/curl", "-q", "--fail", "--silent", "--show-error",
                    "--location", "--proto", "=https", "--proto-redir", "=https",
                    "--max-filesize", str(SIZE), "--max-time", "180", URL],
                   stdout=stream, check=True, timeout=190)
    verify(stream)


def ready(enabled):
    paths = ["/health/", "/", "/1967", "/intercal", "/uranus", ENGINE,
             f"/intercal/{REV}/site/ick.wasm"]
    for _ in range(20):
        try:
            for path in paths:
                expected = "404" if not enabled and path.startswith(("/intercal", "/uranus")) else "200"
                code = subprocess.check_output([
                    "/usr/bin/curl", "-q", "--noproxy", "*", "--max-time", "5", "-sI",
                    "-H", "Host: arthexis.com", "-o", "/dev/null", "-w", "%{http_code}",
                    "http://127.0.0.1:8888" + path], text=True)
                if code != expected:
                    break
            else:
                return
        except subprocess.CalledProcessError:
            pass
        time.sleep(1)
    raise RuntimeError("Unexpected Arthexis route state")


def restart():
    for args in (["daemon-reload"], ["restart", "arthexis.service"]):
        subprocess.run(["/usr/bin/systemctl", *args], timeout=100, check=True)


def install():
    config = f"[Service]\nEnvironment=ARTHEXIS_INTERCAL_ZIP={ZIP}\n".encode()
    trusted(BASE, True)
    trusted(DROP.parent.parent, True)
    had_dir = os.path.lexists(DROP.parent)
    if had_dir:
        trusted(DROP.parent, True)
    had_zip = os.path.lexists(ZIP)
    if had_zip:
        trusted(ZIP)
        with ZIP.open("rb") as stream:
            verify(stream)
    if os.path.lexists(DROP):
        trusted(DROP)
        require(had_zip and DROP.read_bytes() == config)
        ready(True)
        return
    ready(False)
    installed = created = linked = False
    try:
        if not had_zip:
            stage(ZIP, download)
            installed = True
            trusted(ZIP)
        if not had_dir:
            DROP.parent.mkdir(mode=0o755)
            created = True
            DROP.parent.chmod(0o755)
        trusted(DROP.parent, True)
        stage(DROP, lambda stream: stream.write(config))
        linked = True
        trusted(DROP)
        restart()
        ready(True)
    except BaseException:
        if linked:
            DROP.unlink()
            restart()
            ready(False)
        if created:
            DROP.parent.rmdir()
        if installed:
            ZIP.unlink()
        raise


def interrupt(*_):
    raise InterruptedError("Intercaller installation cancelled")


if __name__ == "__main__":
    require(socket.gethostname().split(".")[0] == "ocpp-abb-1" and os.geteuid() == 0)
    require(sys.argv[1:] == [APP] and not os.path.lexists(BASE / ".activation-pending"))
    require((BASE / "current").resolve(strict=True) == BASE / "releases" / APP / "source")
    signal.signal(signal.SIGTERM, interrupt)
    install()
    print(f"INTERCALLER_VERIFIED {REV} {SHA} {SIZE}")
