"""Privileged disposable fixture only; never run against a real runner."""
import importlib.util
import os
from pathlib import Path
import sys
import time

root = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location("runner_diag_guard", root / "scripts/runner-diag-guard.py")
module = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = module
spec.loader.exec_module(module)
path = Path(sys.argv[1]).resolve(strict=True)
assert path.parent == Path("/tmp") and path.name.startswith("gway-runner-diag-ci.")
assert module.checked_mount(path)
original = path / "SelfUpdate-held.log"
original.write_text("unknown artifacts remain")
notes = []
held = None
# Fill the bounded disposable filesystem with closed pages. At least one
# active inode is protected and the newest pages remain.
for n in range(31):
    page = path / f"Worker_20261224-1200{n:02d}-utc.log"
    with page.open("wb") as f:
        os.posix_fallocate(f.fileno(), 0, 4 * module.MIB)
    os.utime(page, (time.time()-10, time.time()-10))
    if n == 0:
        held = page.open("rb")
guard = module.Guard(path, notify=notes.append,
                     open_inodes=lambda: {module.Guard.key(os.fstat(held.fileno()))})
try:
    assert guard.used() >= module.HIGH
    guard.scan()
    assert guard.used() <= module.LOW, guard.used()
    assert (path / "Worker_20261224-120000-utc.log").exists()
    assert (path / "Worker_20261224-120030-utc.log").exists()
    assert original.read_text() == "unknown artifacts remain"
    assert "runner_diagnostics pressure" in notes
    # New real allocated bytes fit after recovery; no raw file on SD.
    with (path / "Worker_20261224-120031-utc.log").open("wb") as f:
        os.posix_fallocate(f.fileno(), 0, 4 * module.MIB)
        f.seek(0)
        f.write(b"[2026-12-24 12:00:31Z ERR  Job] do not retain raw payload\n")
    guard.scan()
    assert "runner_diagnostics worker_error" in notes
    assert all("raw payload" not in s for s in notes)
finally:
    held.close()
    guard.close()
print("Disposable 128 MiB tmpfs pressure and recovery passed")
