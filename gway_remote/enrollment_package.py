"""Reviewed one-time Watchtower package transition. No service or SQL operations."""

import ctypes
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import tempfile


# SHA256 over the 329 retained files from 8463712ebeb3b2ba366a5848fe2164755944c505.
BASELINE = "f81c258a706a06bb0bde186de0768ba9402f105ffa5cf3d23aca617695754801"
# Last blobs before deletion. Older additive installs can span multiple releases.
RETIRED = {
    # 4c3fb5b5^ (also identical at 8463712)
    "box_capture_scope.py": "6c5ce8d3bd9e6b0d066e921a2ba4726646a965f32504869730357378d4a5cb79",
    "box_rehearsal.py": "abdf580396af8c30c629c723a20006ab26aeba2e56b6b9b45c478c71d79ae772",
    "box_writer_runtime.py": "e2414cae9199a4603e5b237e25bfedebfce178e52cca49fae24611274c51ec96",
    "maintenance_fence_effect_inventory.py": "c52df40efd2d256cbc46122786e8f5a654a2995e24fbcb88cfc69df308a9ff52",
    # b3860cc4^, 1309d10d^, 98b391df^
    "android_rc_precreate.py": "3a4747b1b1dbc9944e2de19375cd4879ea812b0dfbaeb1cdd81d79d1a8b91e96",
    "github_read_mcp.py": "329f59306406a4852b79473c70b7acd5892fe1de0d7874072d30b3b3f3c5da7b",
    "github_workflows_mcp.py": "e771fb0212c52dcea89501923e2967c7f4118ee3074d379ba392575256be11cb",
    # 597f5c1f^
    "simulator_exit_monitor.py": "dc30c3c3f335e132ffa84e84bcb61a797fac5611457a6edd44e1258e9353a5e4",
    "simulator_network.py": "f290e7455d8a35460819a8e1b0a346ff5c6bd42aa7682a7b67746a34e15127ba",
    "simulator_runner.py": "bac1387d8561b2110d99b490a9d62da920e7d80b4c6ad7ad0fa115c015b5ec68",
    # 7954f791^
    "agent_issue_repositories.py": "99b0de5bf6eab48259f780603d3e6823f44d0569084f168b963fd265a9d4f498",
}


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def directories(names):
    """Git stores paths, so only their non-root ancestors are reviewed directories."""
    return {str(parent) + "/" for name in names for parent in Path(name).parents
            if parent != Path(".")}


def inventory(root, owner=None, allowed=None):
    """Fail on traversal errors, special files, links and writable installed paths."""
    files = {}
    if root.resolve(strict=True) != root:
        raise RuntimeError("unexpected package root")

    def visit(path):
        info = path.lstat()
        if owner is not None and (info.st_uid != owner or info.st_mode & 0o022):
            raise RuntimeError("unprotected package entry")
        key = str(path.relative_to(root))
        if stat.S_ISDIR(info.st_mode):
            children = list(path.iterdir())
            if path != root:
                files[key + "/"] = None
            before = len(files)
            for child in children:
                visit(child)
            # Exclude only nonempty caches whose every entry passed the checks
            # below. An empty directory alone is never proof of a derived cache.
            if (path != root and path.name == "__pycache__" and children
                    and len(files) == before and all(child.is_file() for child in children)):
                del files[key + "/"]
        elif not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or path == root:
            raise RuntimeError("unsafe package entry")
        elif path.parent.name == "__pycache__" and re.fullmatch(
                r"[\w]+\.cpython-\d+(?:\.opt-\d+)?\.pyc", path.name):
            sibling = path.parent.parent / (path.name.split(".")[0] + ".py")
            if (not sibling.is_file() or
                    (allowed is not None and str(sibling.relative_to(root)) not in allowed)):
                if allowed is None:
                    raise RuntimeError("unrecognized checkout cache")
                files[key] = None
            # Derived caches stay inside the saved directory. Never install them.
            return
        elif allowed is not None and key not in allowed:
            files[key] = None  # Never read arbitrary extra file contents.
        else:
            files[key] = hashlib.sha256(path.read_bytes()).hexdigest()

    visit(root)
    if allowed is None:
        paths = {key for key in files if not key.endswith("/")}
        if files.keys() - paths != directories(paths):
            raise RuntimeError("unexpected package directory")
    return files


def classify(expected, actual):
    observed = {key for key in actual if key.endswith("/")}
    actual = {key: value for key, value in actual.items() if key not in observed}
    expected = {key: value for key, value in expected.items() if not key.endswith("/")}
    extras = actual.keys() - expected.keys()
    known = {key: actual[key] for key in extras if key in RETIRED and actual[key] == RETIRED[key]}
    retained = {key: actual[key] for key in actual.keys() & expected.keys()}
    # Derive the historical or current layout from the authenticated file set.
    required = directories(retained.keys() | known.keys())
    unexpected = observed - required
    return {"installed_extra_file_count": len(extras),
            "installed_unknown_directory_count": len(unexpected),
            "installed_retired_sha256": known,
            "installed_unknown_extra_count": len(extras) - len(known) + len(unexpected),
            "installed_inventory_ready": bool(expected) and observed == required and len(known) == len(extras)
            and (retained == expected or digest(retained) == BASELINE)}


def snapshot(source, installed, owner=0):
    parent = installed.parent
    info = parent.lstat()
    if parent.resolve(strict=True) != parent or info.st_uid != owner or info.st_mode & 0o022:
        raise RuntimeError("unprotected installation root")
    expected = inventory(source)
    actual = inventory(installed, owner, expected.keys() | RETIRED.keys())
    report = classify(expected, actual)
    return expected, actual, report


def ticket(source, installed, owner=0):
    expected, actual, report = snapshot(source, installed, owner)
    if not report["installed_inventory_ready"]:
        raise RuntimeError("unrecognized installed package")
    return digest([expected, actual])


def sync_dir(path):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def exchange(source, installed, approved, owner=0):
    """Linux renameat2 swaps directories atomically, preserving the original tree."""
    expected, actual, report = snapshot(source, installed, owner)
    if not report["installed_inventory_ready"] or digest([expected, actual]) != approved:
        raise RuntimeError("package changed before staging")
    private = Path(tempfile.mkdtemp(prefix=".enrollment-recovery-", dir=installed.parent))
    saved = private / "gway_remote"
    saved.mkdir(mode=0o755)
    for name, checksum in expected.items():
        if name.endswith("/"):
            continue
        target = saved / name
        target.parent.mkdir(parents=True, exist_ok=True)
        data = (source / name).read_bytes()
        if hashlib.sha256(data).hexdigest() != checksum:
            raise RuntimeError("checkout changed during staging")
        with target.open("xb") as stream:
            stream.write(data)
            stream.flush()
            os.fchmod(stream.fileno(), 0o644)
            os.fsync(stream.fileno())
    for directory in sorted({p for name in expected for p in (saved / name).parents
                             if p.is_relative_to(saved)}, reverse=True):
        directory.chmod(0o755)
        sync_dir(directory)
    sync_dir(private)
    sync_dir(installed.parent)
    if inventory(saved, owner) != expected or ticket(source, installed, owner) != approved:
        raise RuntimeError("package changed during staging")
    # AT_FDCWD, RENAME_EXCHANGE. Fail closed on unsupported libc/filesystems.
    rename = ctypes.CDLL(None, use_errno=True).renameat2
    if rename(-100, os.fsencode(saved), -100, os.fsencode(installed), 2):
        raise RuntimeError("package exchange failed")
    sync_dir(private)
    sync_dir(installed.parent)
    if ticket(source, saved, owner) != approved or inventory(installed, owner) != expected:
        raise RuntimeError("recovery or deployed package failed verification")
    return saved
