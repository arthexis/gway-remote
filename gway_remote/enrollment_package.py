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


class InventoryError(RuntimeError):
    """Only fixed codes, never filesystem paths or exception text."""


def _reason(exc):
    if isinstance(exc, InventoryError):
        return exc.args[0]
    if isinstance(exc, PermissionError):
        return "access_denied"
    if isinstance(exc, FileNotFoundError):
        return "missing"
    if isinstance(exc, NotADirectoryError):
        return "not_directory"
    if isinstance(exc, RecursionError):
        return "depth_limit"
    return "io_error" if isinstance(exc, OSError) else "resolution_error"


def _protect(info, owner):
    if info.st_uid != owner:
        raise InventoryError("directory_owner" if stat.S_ISDIR(info.st_mode) else "file_owner")
    if info.st_mode & 0o002:
        raise InventoryError("directory_world_writable" if stat.S_ISDIR(info.st_mode) else "file_world_writable")
    if info.st_mode & 0o020:
        raise InventoryError("directory_group_writable" if stat.S_ISDIR(info.st_mode) else "file_group_writable")


def inventory(root, owner=None, allowed=None, *, on_error=None):
    """Fail on traversal errors, special files, links and writable installed paths."""
    files = {}
    if root.resolve(strict=True) != root:
        raise InventoryError("root_alias")

    def visit(path):
        info = path.lstat()
        if stat.S_ISLNK(info.st_mode):
            raise InventoryError("symlink")
        if owner is not None:
            _protect(info, owner)
        key = str(path.relative_to(root))
        if stat.S_ISDIR(info.st_mode):
            children = list(path.iterdir())
            if path != root:
                files[key + "/"] = None
            failed = False
            before = len(files)
            for child in children:
                try:
                    visit(child)
                except (OSError, RuntimeError) as exc:
                    if on_error is None:
                        raise
                    # Only read-only inspection may continue with safe siblings.
                    failed = True
                    relative = child.relative_to(root)
                    scope = ("cache" if "__pycache__" in relative.parts else
                             "retired" if str(relative) in RETIRED else
                             "reviewed" if str(relative) in allowed or str(relative) + "/" in allowed
                             else "other")
                    on_error(scope, exc, relative)
            # Exclude only nonempty caches whose every entry passed the checks
            # below. An empty directory alone is never proof of a derived cache.
            if (path != root and path.name == "__pycache__" and children
                    and not failed and len(files) == before and all(child.is_file() for child in children)):
                del files[key + "/"]
        elif path == root:
            raise InventoryError("not_directory")
        elif not stat.S_ISREG(info.st_mode):
            raise InventoryError("special_file")
        elif info.st_nlink != 1:
            raise InventoryError("hardlink")
        elif path.parent.name == "__pycache__" and re.fullmatch(
                r"[\w]+\.cpython-\d+(?:\.opt-\d+)?\.pyc", path.name):
            sibling = path.parent.parent / (path.name.split(".")[0] + ".py")
            if (not sibling.is_file() or
                    (allowed is not None and str(sibling.relative_to(root)) not in allowed)):
                if allowed is None:
                    raise InventoryError("checkout_cache")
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
            raise InventoryError("unexpected_directory")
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
            "installed_retained_matches_baseline": digest(retained) == BASELINE,
            "installed_retained_matches_checkout": retained == expected,
            "installed_unknown_cache_directory_count": sum(
                Path(name).name == "__pycache__" for name in unexpected),
            "installed_unknown_directory_count": len(unexpected),
            "installed_retired_sha256": known,
            "installed_unknown_extra_count": len(extras) - len(known) + len(unexpected),
            "installed_inventory_ready": bool(expected) and observed == required and len(known) == len(extras)
            and (retained == expected or digest(retained) == BASELINE)}


def _check_parent(parent, owner):
    if parent.resolve(strict=True) != parent:
        raise InventoryError("parent_alias")
    _protect(parent.lstat(), owner)


def snapshot(source, installed, owner=0):
    _check_parent(installed.parent, owner)
    expected = inventory(source)
    actual = inventory(installed, owner, expected.keys() | RETIRED.keys())
    report = classify(expected, actual)
    return expected, actual, report


def _rejected_kind(root, relative, owner, matched):
    """Diagnostic only. Never follow links, execute bytecode or release a novel digest."""
    path = root / relative
    info = path.lstat()
    if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_uid != owner
            or stat.S_IMODE(info.st_mode) & 0o7002 or not info.st_mode & 0o020):
        return "unsafe_or_changed"
    key = str(relative)
    if key in RETIRED:
        # Only reviewed top-level paths, bounded reads, no alias or special file.
        if len(relative.parts) != 1 or info.st_size > 1024 * 1024:
            return "outside_bounds"
        with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_NOATIME), "rb") as stream:
            def stable():
                current = os.fstat(stream.fileno())
                return (current == info and current.st_ctime_ns == info.st_ctime_ns
                        and current.st_mtime_ns == info.st_mtime_ns)

            if not stable():
                return "changed"
            data = stream.read(info.st_size + 1)
            if len(data) != info.st_size or not stable() or path.lstat() != info:
                return "changed"
        if hashlib.sha256(data).hexdigest() != RETIRED[key]:
            return "retired_mismatch"
        matched[key] = RETIRED[key]
        return "retired_match"
    if relative.parent.name == "__pycache__" and re.fullmatch(
            r"[\w]+\.cpython-\d+(?:\.opt-\d+)?\.pyc", relative.name):
        return "cache_shape"
    return "other_shape"


def inspect_inventory(source, installed, owner=0):
    """Report bounded evidence. Partial observations never authorize a ticket."""
    errors = {}

    rejected = []

    def record(scope, exc, relative=None):
        key = scope + "." + _reason(exc)
        errors[key] = errors.get(key, 0) + 1
        if key in {"retired.file_group_writable", "cache.file_group_writable"}:
            rejected.append(relative)

    result = {"installed_inventory_ready": False, "installed_inventory_complete": False,
              "installed_extra_file_count": None, "installed_inventory_errors": errors}
    stage = "parent"
    try:
        _check_parent(installed.parent, owner)
        stage = "checkout"
        expected = inventory(source)
        stage = "installed_root"
        actual = inventory(installed, owner, expected.keys() | RETIRED.keys(), on_error=record)
        evidence = classify(expected, actual)
    except (OSError, RuntimeError) as exc:
        record(stage, exc)
        return result

    result["installed_ledger_module_sha256"] = actual.get("watchtower_enrollment_ledger.py")
    if errors:
        # Keep rejected entries out of actual, readiness and the protected match list.
        matched, counts = {}, {}
        for relative in sorted(rejected, key=lambda p: p.parent.name == "__pycache__"):
            try:
                kind = _rejected_kind(installed, relative, owner, matched)
            except (OSError, RuntimeError):
                kind = "unreadable"
            if kind == "cache_shape":
                sibling = str(relative.parent.parent / (relative.name.split(".")[0] + ".py"))
                if sibling in matched or sibling in evidence["installed_retired_sha256"]:
                    kind = "cache_retired_source"
                elif sibling in actual and sibling in expected:
                    kind = "cache_reviewed_path"
                else:
                    kind = "cache_unmatched_source"
            counts[kind] = counts.get(kind, 0) + 1
        result["rejected_group_writable_counts"] = counts
        if matched:
            result["rejected_retired_match_sha256"] = matched
        # No totals or empty match list on an incomplete traversal.
        for field in ("retained_matches_baseline", "retained_matches_checkout",
                      "unknown_directory_count", "unknown_cache_directory_count"):
            result["observed_" + field] = evidence["installed_" + field]
        result["observed_extra_file_count"] = evidence["installed_extra_file_count"]
        result["observed_unknown_extra_count"] = evidence["installed_unknown_extra_count"]
        if evidence["installed_retired_sha256"]:
            result["observed_retired_sha256"] = evidence["installed_retired_sha256"]
    else:
        result.update(evidence)
        result["installed_inventory_complete"] = True
    return result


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
    saved = _stage(source, installed, expected, private)
    if inventory(saved, owner) != expected or ticket(source, installed, owner) != approved:
        raise RuntimeError("package changed during staging")
    _swap(saved, installed)
    if ticket(source, saved, owner) != approved or inventory(installed, owner) != expected:
        raise RuntimeError("recovery or deployed package failed verification")
    return saved


def _stage(source, installed, expected, private):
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
    return saved


def _swap(saved, installed):
    private = saved.parent
    # AT_FDCWD, RENAME_EXCHANGE. Fail closed on unsupported libc/filesystems.
    rename = ctypes.CDLL(None, use_errno=True).renameat2
    if rename(-100, os.fsencode(saved), -100, os.fsencode(installed), 2):
        raise RuntimeError("package exchange failed")
    sync_dir(private)
    sync_dir(installed.parent)
