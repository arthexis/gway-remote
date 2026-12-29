"""Durable per-component attempt journal, written before invoking an installer."""
import json
import os
from pathlib import Path
import tempfile
from datetime import datetime, timezone

from .reconcile import TARGETS

DEFAULT_DIR = Path.home() / ".local/state/gway-remote"
NAMES = frozenset(name for name, _ in TARGETS)


def _read(path):
    """A corrupt journal fails closed rather than causing repeated installations."""
    if path.is_symlink():
        raise ValueError("invalid attempt journal")
    if not path.exists():
        return {}
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or any(
        not isinstance(name, str) or not isinstance(item, dict) or
        not isinstance(item.get("sha"), str) for name, item in data.items()
    ):
        raise ValueError("invalid attempt journal")
    return data


def receipt_path(directory, name):
    if name not in NAMES:
        raise ValueError("invalid component")
    return Path(directory) / ("attempt-" + name + ".json")


def read_attempt(directory, name):
    path = receipt_path(directory, name)
    if not os.path.lexists(path):
        return _read(Path(directory) / "attempts.json").get(name)
    data = _read(path)
    if set(data) != {name}:
        raise ValueError("invalid component receipt")
    return data[name]


def read_attempts(directory=DEFAULT_DIR):
    """Overlay new invoker receipts on the read-only pre-migration snapshot."""
    entries = _read(Path(directory) / "attempts.json")
    for name in sorted(NAMES):
        if os.path.lexists(receipt_path(directory, name)):
            entries[name] = read_attempt(directory, name)
    return entries


def _save(directory, name, data):
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    fd, filename = tempfile.mkstemp(prefix=".attempts-", dir=directory)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as output:
            json.dump(data, output, indent=2, sort_keys=True)
            output.write("\n")
            output.flush()
            os.fsync(output.fileno())
        os.replace(filename, receipt_path(directory, name))
        dir_fd = os.open(directory, os.O_RDONLY)
        try:
            os.fsync(dir_fd)
        finally:
            os.close(dir_fd)
    finally:
        if os.path.exists(filename):
            os.unlink(filename)


def mark(name, sha, status, directory=DEFAULT_DIR, error=None, log=None):
    if name not in NAMES or status not in ("started", "installed", "staged", "failed"):
        raise ValueError("invalid attempt")
    from .reconcile import _SHA
    if not _SHA.fullmatch(sha):
        raise ValueError("invalid revision")
    from .logs import sanitize
    read_attempt(directory, name)
    entries = {}
    entries[name] = {"sha": sha.lower(), "status": status,
                     "at": datetime.now(timezone.utc).isoformat(),
                     **({"error": sanitize(str(error))[:500]} if error else {}),
                     **({"log": log} if log else {})}
    _save(directory, name, entries)


def attempted_shas(directory=DEFAULT_DIR):
    return {name: entry["sha"] for name, entry in read_attempts(directory).items()
            if name in NAMES}
