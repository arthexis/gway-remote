"""Bounded, private installation logs and safe log export."""
from datetime import datetime, timezone
import os
from pathlib import Path
import re

from .attempts import DEFAULT_DIR, read_attempts
from .reconcile import TARGETS

MAX_LOG_BYTES = 2 * 1024 * 1024
NAMES = frozenset(name for name, _ in TARGETS)
_SECRET = [
    re.compile(r"(?i)(authorization\s*[:=]\s*(?:bearer|basic)\s+)\S+"),
    re.compile(r"(?i)((?:ghp_|gho_|ghu_|ghs_|ghr_|github_pat_)[A-Za-z0-9_]+)"),
    re.compile(r"(?i)((?:token|password|secret|api[_-]?key)\s*[:=]\s*)\S+"),
    re.compile(r"(?i)(https?://)[^\s/@:]+:[^\s/@]+@"),
]


def sanitize(value):
    value = value.replace("\x00", "")
    value = re.sub(r"""(?i)((?:token|password|secret|api[_-]?key)["']?\s*[:=]\s*)(["'])(.*?)\2""",
                   r"\1\2[REDACTED]\2", value)
    value = _SECRET[0].sub(r"\1[REDACTED]", value)
    value = re.sub(r"(?i)(\bBearer\s+)\S+", r"\1[REDACTED]", value)
    value = _SECRET[1].sub("[REDACTED]", value)
    value = _SECRET[2].sub(r"\1[REDACTED]", value)
    return _SECRET[3].sub(r"\1[REDACTED]@", value)


def log_filename(name, sha):
    if name not in NAMES or not re.fullmatch(r"[0-9a-fA-F]{40}", sha):
        raise ValueError("invalid log identity")
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    return f"{stamp}-{name}-{sha[:12].lower()}.log"


def matches_attempt(filename, component, sha):
    return (isinstance(filename, str) and component in NAMES and isinstance(sha, str)
            and re.fullmatch(r"[a-f0-9]{40}", sha) is not None
            and re.fullmatch(r"[0-9]{8}T[0-9]{12}Z-" + re.escape(component)
                             + "-" + sha[:12] + r"\.log", filename) is not None)


def artifact(folder, filename):
    """Resolve new bounded evidence or the original private file."""
    folder = Path(folder)
    recent = folder / "failures"
    if not recent.is_symlink() and (recent / filename).is_file():
        return recent / filename
    return folder / filename


def list_logs(directory=DEFAULT_DIR, name=None):
    if name is not None and name not in NAMES:
        raise ValueError("unknown component")
    folder = Path(directory) / "logs"
    if not folder.is_dir():
        return []
    folders = [folder]
    recent = folder / "failures"
    if recent.is_dir() and not recent.is_symlink():
        folders.append(recent)
    return sorted(
        (p for root in folders for p in root.iterdir()
         if p.is_file() and not p.is_symlink() and p.name.endswith(".log")
         and (name is None or f"-{name}-" in p.name)),
        key=lambda p: p.name, reverse=True,
    )


def _receipts(directory, name=None):
    try:
        attempts = read_attempts(directory)
    except (OSError, ValueError):
        # Historical artifacts remain readable even if status reports corruption.
        return {}
    receipts = {}
    for component, row in attempts.items():
        if component not in NAMES or (name and name != component):
            continue
        filename = row.get("log")
        sha = row["sha"]
        if matches_attempt(filename, component, sha):
            state = row.get("status", "unknown")
            error = sanitize(str(row.get("error", "")))[:500]
            receipts[filename] = f"{component} {sha} {state} {error}".rstrip()
    return receipts


def log_names(directory=DEFAULT_DIR):
    return sorted({p.name for p in list_logs(directory)} | set(_receipts(directory)),
                  reverse=True)


def read_log(directory=DEFAULT_DIR, name=None, lines=100):
    if lines < 1 or lines > 10000:
        raise ValueError("lines must be between 1 and 10000")
    files = list_logs(directory, name)
    receipts = _receipts(directory, name)
    if receipts:
        # Use the exact attempt even if the clock moved backwards on reboot.
        filename = max(receipts)
        files = [p for p in files if p.name == filename]
        if not files or not files[0].stat().st_size:
            return "\n".join(receipts[filename].splitlines()[-lines:])
    if not files:
        return None
    # Bounded reads even when the underlying installer produced excessive output.
    with files[0].open("rb") as handle:
        handle.seek(0, os.SEEK_END)
        size = handle.tell()
        handle.seek(max(0, size - MAX_LOG_BYTES))
        content = handle.read(MAX_LOG_BYTES).decode("utf-8", errors="replace")
    if size > MAX_LOG_BYTES:
        content = content.partition("\n")[2]
    return "\n".join(sanitize(content).splitlines()[-lines:])


def export_log(source, destination):
    """Produce a bounded, sanitized copy; never upload private raw logs."""
    with Path(source).open("rb") as handle:
        raw = handle.read(MAX_LOG_BYTES + 1)
    truncated = len(raw) > MAX_LOG_BYTES
    text = sanitize(raw[:MAX_LOG_BYTES].decode("utf-8", errors="replace"))
    if truncated:
        text += "\n[TRUNCATED: log exceeded 2 MiB]\n"
    Path(destination).write_text(text, encoding="utf-8")
    return text
