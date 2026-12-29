"""Offline retirement during the reviewed 001 receiver installation only."""
import hashlib
import json
import os
from pathlib import Path
import re
import socket
import stat
import subprocess
import sys

UNIT = "gway-box-owner-proposal.service"
REV = "17ee6ac11ca04ef5b1df1289f936b7814d130471"
FRAGMENT = "[Unit]\nDescription=Prepare an inert Box owner proposal for 001\nConditionHost=gway-001\nConditionPathExists=/etc/gway-box/owner-proposal-approval.json\nConditionPathExists=!/opt/gway-box-owner/disabled\n\n[Service]\nType=oneshot\nUser=root\nGroup=root\nUMask=0077\nExecStart=/usr/bin/python3 -IBS /opt/gway-box-owner-review/17ee6ac11ca04ef5b1df1289f936b7814d130471/proposal.py\nStateDirectory=gway-box-owner-review\nStateDirectoryMode=0700\nTimeoutStartSec=90\nRestart=no\nNoNewPrivileges=yes\nCapabilityBoundingSet=\nProtectSystem=strict\nProtectHome=read-only\nPrivateDevices=yes\nPrivateNetwork=yes\nPrivateIPC=yes\nProtectKernelTunables=yes\nProtectKernelModules=yes\nProtectKernelLogs=yes\nProtectControlGroups=yes\nProtectClock=yes\nProtectHostname=yes\nRestrictNamespaces=yes\nRestrictSUIDSGID=yes\nSystemCallFilter=~@mount @network-io @reboot @swap @module @raw-io\nStandardInput=null\nStandardError=null\nStandardOutput=journal\n".encode()
# Public git blob identities of replaced receivers, never a directory wildcard.
RETIRED = {
    "c4f13bad0eed4712622366aabcbf54433fa7edc2",  # 1299
    "f5b8d80bad0ef9b7e6dff6d27974d4b08f2dbdf2",  # 1297
    "4bf57cab0623da803f4ea67e56947738d4041c8d",  # 1298
    "ea9ba542c7bead0700ace1156d1f66e225767eab",  # 1300
    "67d96807405e3597892bf32c70b2bc51447dec44",  # 1303
    "d175c11e2cbc0df092d87ee308b5f1a87f853c7b",  # 1304
    "f60fd3171afd2c0090e4b94c63512c7d59b30aa1",  # 1308
    "2b873b3bff05a28e50f94ab301377731a7bcbdc8",  # 1307
    "575cfa6f907b272afc39e29c68eb8de2754275d1",  # 1306
    "538d8a8348150423a3b9451c17ce9c2a720c3d23",  # 1305
    "5fdf85fe72e7ad6a11c8e4de2628e92c057e60a1",  # 1309
    "3291a65e8b1817d70a150bdc9c1a7321f7ea101d",  # 1310
    "287c342476d64a866264b58286dc5b1102ac1a2a",  # 1312
    "fba053ed1fe2112efad7ca3812230e3a6a3be4f8",  # 1311
    "67d66fd5da3249de67ae815a66098a324ce499bd",  # 1313
}


def check(value):
    if not value:
        raise ValueError("unsafe or conflicting Box migration")


def trusted(root, path, directory=False):
    for part in [root, *(root / p for p in reversed(path.relative_to(root).parents)), path]:
        info = part.lstat()
        check(info.st_uid == os.geteuid() and not info.st_mode & 0o022)
        if part != path or directory:
            check(stat.S_ISDIR(info.st_mode))
        else:
            check(stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and info.st_size < 1048576)


def read(root, path):
    trusted(root, path)
    return path.read_bytes()


def blob(data):
    return hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()


def ctl(*args):
    return subprocess.check_output(["/usr/bin/systemctl", *args], timeout=30,
                                   env={"PATH": "/usr/bin:/bin", "LC_ALL": "C"}, text=True)


def state(unit):
    fields = ("LoadState,ActiveState,FragmentPath,DropInPaths,Job,TriggeredBy,"
              "RequiredBy,WantedBy,UnitFileState,NeedDaemonReload")
    try:
        rows = ctl("show", "--all", "--property=" + fields, unit)
    except subprocess.CalledProcessError as error:
        if error.returncode != 4 or "LoadState=not-found" not in error.output.splitlines():
            raise
        rows = error.output
    props = dict(row.split("=", 1) for row in rows.splitlines())
    check(props["ActiveState"] == "inactive" and props["Job"] in ("", "0"))
    check(all(not props[key] for key in ("DropInPaths", "TriggeredBy", "RequiredBy", "WantedBy")))
    if props["LoadState"] == "not-found":
        check(not props["FragmentPath"])
        return False
    check(props["LoadState"] == "loaded" and props["UnitFileState"] == "static"
          and props["FragmentPath"] == "/etc/systemd/system/" + unit)
    return True


def save(root, path):
    vault = path.parent / ".retired"
    vault.mkdir(mode=0o700, exist_ok=True)
    trusted(root, vault, True)
    check(stat.S_IMODE(vault.stat().st_mode) == 0o700)
    target = vault / (path.name + ".saved")
    check(not os.path.lexists(target))
    trusted(root, path)
    path.rename(target)
    for directory in (vault, path.parent):
        fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


def retire(root, revision, source):
    base = root / "opt/gway-box-owner"
    check(re.fullmatch("[0-9a-f]{40}", revision) and not os.path.lexists(base / "disabled"))
    for name in ("box-owner.py", "deploy-gway-box-timer.py"):
        data = read(root, base / revision / name)
        check(data == (source / name).read_bytes() and blob(data) not in RETIRED)
    check(state("gway-box-owner-once.service"))
    old = []
    for folder in base.iterdir():
        if folder.name == revision or not re.fullmatch("[0-9a-f]{40}", folder.name):
            continue
        trusted(root, folder, True)
        path = folder / "box-owner.py"
        if os.path.lexists(path) and blob(read(root, path)) in RETIRED:
            old.append(path)
    unit = root / "etc/systemd/system" / UNIT
    adapter = root / "opt/gway-box-owner-review" / REV / "proposal.py"
    loaded = state(UNIT)
    exists = os.path.lexists(unit)
    if exists:
        check(loaded and read(root, unit) == FRAGMENT)
    elif loaded:
        check(read(root, unit.parent / ".retired" / (UNIT + ".saved")) == FRAGMENT)
    if os.path.lexists(adapter):
        marker = root / "etc/gway-box/owner-proposal-approval.json"
        check(json.loads(read(root, marker)) == dict(
            operation="stage-001-owner-proposal-v1", node="gway-001", revision=REV,
            adapter_sha256=hashlib.sha256(read(root, adapter)).hexdigest()))
        old.append(adapter)
    for path in ([unit] if exists else []) + old:
        vault = path.parent / ".retired"
        if os.path.lexists(vault):
            trusted(root, vault, True)
            check(stat.S_IMODE(vault.stat().st_mode) == 0o700)
            check(not os.path.lexists(vault / (path.name + ".saved")))
    check(not os.path.lexists(base / "disabled"))
    if exists:
        save(root, unit)
    if loaded:
        ctl("daemon-reload")
        check(not state(UNIT))
    for path in old:
        save(root, path)
    return bool(old or loaded)


if __name__ == "__main__":
    check(len(sys.argv) == 2 and os.getresuid() == (0, 0, 0)
          and socket.gethostname().split(".")[0] == "gway-001")
    changed = retire(Path("/"), sys.argv[1], Path(__file__).parent)
    print("retired" if changed else "unchanged")
