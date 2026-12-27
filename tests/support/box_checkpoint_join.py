"""Disposable runner. Exercise the real archive guard, without granting admission."""
from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess
import tempfile

from gway_agent_ops import release_effect, release_state
from gway_repo import release_guard
from tests.support.legacy_box.box_release_proof import sequence


def rejected(call):
    try:
        call()
    except (OSError, ValueError):
        return
    raise AssertionError("invalid checkpoint accepted")


def exercise(module, root):
    # Large disposable owner payloads to reach the exact production cap.
    log = root / ".release-events-v1"
    args = (root, "prune", ["a"*40]*1300)
    for _ in range(60):
        previous = log.read_bytes() if log.exists() else b""
        try:
            intent = module._record(*args)
        except FileNotFoundError:
            break
        module._record(*args, intent)
    else:
        raise AssertionError("missing retention bound")
    assert len(previous) > 4000000 and log.read_bytes() == previous
    tip = sha256(previous).hexdigest()
    archive = Path("/var/lib/gway-box/release-checkpoints") / root.name / tip
    assert not archive.exists()

    def seal(mode):
        subprocess.run(["sudo", "-n", "install", "-D", "-o", "0", "-g", str(os.getegid()),
                        "-m", mode, str(log), str(archive)], check=True)

    seal("0640")
    rejected(lambda: module._record(*args))
    assert log.read_bytes() == previous
    seal("0440")
    new = module._record(*args)
    assert json.loads(log.read_bytes())["generation"] == tip
    module._record(*args, new)
    assert archive.read_bytes() == previous
    assert len(log.read_bytes().splitlines()) == 2
    def identity(path):
        return [path.stat().st_dev, path.stat().st_ino]
    pin = dict(generation=tip, tip=sha256(log.read_bytes()).hexdigest(), events=2,
               identity=identity(log))
    lock = identity(root / ".deploy.lock")
    sequence(root, lock, pin)
    rejected(lambda: sequence(root, lock, dict(pin, tip=tip)))
    module._record(*args)
    rejected(lambda: sequence(root, lock, dict(pin, events=3, tip=sha256(log.read_bytes()).hexdigest())))


if __name__ == "__main__":
    assert os.environ["GITHUB_ACTIONS"] == "true" and os.getuid() > 0
    with tempfile.TemporaryDirectory() as temp:
        home = Path(temp)
        repo = home / "gway-repo"
        with release_guard._hold(repo, create=True):
            exercise(release_guard, repo)
        with release_state.locked(home) as agent:
            exercise(release_effect, agent)
    print("Both writer caps refused missing and unsealed checkpoints, preserved the sealed prefix and rejected replay")
