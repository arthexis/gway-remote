"""Manual, offline test against separately reviewed public source checkouts only."""
from contextlib import contextmanager
from dataclasses import replace
import fcntl
import os
from pathlib import Path
import subprocess
import sys
from unittest.mock import patch

from tests.core.test_held_provider_set import HeldSetTests


PINS = (
    ("2da45ec7a339fe0ed84854f14b2f40d5f44b8817", "src"),
    ("fb838816550cf3c94955f325db8584f2212fab19", "scripts"),
    ("a4b41cc5818eb831da2313a6df1bdd9d57de8771", "."),
)


def main(paths):
    if len(paths) != len(PINS) or os.geteuid() == 0 or not sys.dont_write_bytecode:
        raise ValueError("use -B with Repo, LCD/Sound and AgentOps checkouts as a non-root user")
    for path, (revision, subdir) in zip(paths, PINS):
        root = Path(path).resolve(strict=True)
        def git(*args):
            return subprocess.check_output(["git", "-C", str(root), *args], text=True).strip()
        if (git("rev-parse", "HEAD") != revision or git("rev-parse", "--show-toplevel") != str(root)
                or git("status", "--porcelain", "--ignored", "--untracked-files=all")):
            raise ValueError("requires pristine pinned source trees")
        sys.path.insert(0, str(root / subdir))

    from gway_repo import release_guard as repo
    import deployment_lock as lcd
    from gway_agent_ops import coordination, maintenance_boundary as ops, release_state

    case = HeldSetTests()
    case.setUp()
    try:
        home = case.root
        dispatch, background = home / "dispatch", home / "background"
        for directory in (dispatch, dispatch / "requests", background):
            directory.mkdir(mode=0o700)
        submit = dispatch / "requests/submission.lock"
        registry, worker = background / "registry.lock", background / "worker.lock"
        root = home / "repo-root"
        root.mkdir(mode=0o700)
        with lcd.open_lock(home, create=True):
            pass
        with release_state.locked(home) as release:
            pass
        for lock in (submit, registry, worker, root / repo.LOCK):
            lock.touch(mode=0o600)

        @contextmanager
        def repository():
            with repo.inventory(root) as sample:
                def read(challenge):
                    result = sample()
                    case.assertEqual(result["staging"], 0)
                    case.assertIsNone(result["pending"])
                    return result
                yield read

        @contextmanager
        def display():
            with lcd.observation_lock(home) as verify:
                yield lambda challenge: verify()

        @contextmanager
        def agent():
            with patch.object(coordination, "load_config", return_value=None), ops._held_owner_boundary(
                    dispatch, background, expected_uid=os.getuid(), canonical=False) as proof, ops._existing_lock(
                    release / release_state.LOCK):
                yield lambda challenge: proof.recheck()

        native = {
            "agentops": (agent, (submit, registry, worker, release / release_state.LOCK)),
            "lcd_sound": (display, (home.joinpath(*lcd.STATE, "deploy.lock"),)),
            "repo": (repository, (root / repo.LOCK,)),
        }
        observed = set()
        for name, (factory, paths) in native.items():
            mode = "READ" if name == "lcd_sound" else "WRITE"
            case.plan[name] = replace(case.plan[name], locks=tuple((p, p.stat(), mode) for p in paths))

            @contextmanager
            def exercise(factory=factory, name=name, paths=paths):
                with factory() as reader:
                    # Observe before yielding so all three partial interfaces get exercised.
                    reader("0"*64)
                    observed.add(name)
                    for path in paths:
                        with path.open() as stream, case.assertRaises(BlockingIOError):
                            fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    yield reader

            case.contexts[name] = exercise

        with patch.dict(os.environ, HOME=str(home)):
            with case.assertRaisesRegex(ValueError, "partial or stale observation"), case.scope():
                case.fail("partial evidence accepted")
        case.assertEqual(observed, set(native))
        print("Native boundaries held together. Partial observations rejected.")
    finally:
        case.doCleanups()


if __name__ == "__main__":
    main(sys.argv[1:])
