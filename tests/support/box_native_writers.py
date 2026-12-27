"""Disposable Linux integration with actual owner packages on PYTHONPATH."""
from contextlib import ExitStack
from dataclasses import replace
import os
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace
from unittest.mock import patch


def main():
    from tests.core.test_box_capture_scope import CaptureTests, scope, broker
    from gway_repo import release_guard as repo
    from gway_agent_ops import release_retention
    import deployment_lock as lcd

    if os.geteuid() == 0:
        raise RuntimeError("requires disposable non-root owner")
    case = CaptureTests("test_both_modes")
    with ExitStack() as stack:
        case.setUp()
        stack.callback(case.doCleanups)
        home = case.state.parent
        stack.enter_context(patch.dict(os.environ, HOME=str(home)))
        stack.enter_context(patch.object(scope.pwd, "getpwuid", return_value=SimpleNamespace(pw_dir=str(home))))
        locks = {}
        for op, relative in scope.NATIVE.items():
            path = home / relative
            path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            path.touch(mode=0o600)
            locks[op] = path
        (home / ".local/share/gway-lcd-sound").mkdir(mode=0o700)
        (home / ".local/share/gway-agent-ops/releases").mkdir(mode=0o700)
        case.rows += tuple(scope.Writer(op, "@base", "publish", path,
                           (path.stat().st_dev, path.stat().st_ino)) for op, path in locks.items())
        case.sources.extend(replace(case.sources[0], source_id=op.split(":")[1]) for op in locks)
        registry = sorted(case.sources, key=lambda s: s.source_id)
        case.auth = replace(case.auth, writers=case.rows,
                            registry_sha256=scope.digest([scope.asdict(s) for s in registry]))
        root = locks["publisher:repo"].parent
        revision = "f"*40
        runner = home / "runner"
        runner.write_text("#!/bin/sh\nexit 1\n")
        runner.chmod(0o700)
        declaration = dict(checkout=str(home), runner=str(runner), revision=revision)
        command = [sys.executable, "-IB", "-c", "import os; os._exit(71)"]

        with case.hold() as check:
            with case.assertRaises(BlockingIOError):
                broker.run("demo", request_id="b"*32, state_dir=case.state,
                           resolve=lambda _: declaration, jobs=case.jobs)
            with case.assertRaises(BlockingIOError):
                repo._supervise(root, "publish", revision, home, command)
            with case.assertRaises(BlockingIOError):
                release_retention.prune(home=home, apply=True)
            with case.assertRaises(lcd.UnsafeLock):
                lcd.verify(home)
            # A real descendant must not inherit nested installation authority.
            prog = """import deployment_lock as lock, release_prune as prune, functools
lock._acquire = functools.partial(lock._acquire, attempts=1, seconds=0)
raise SystemExit(prune.main(['--apply']))"""
            result = subprocess.run([sys.executable, "-B", "-c", prog], cwd=home,
                                    timeout=10, capture_output=True, check=False)
            case.assertEqual(result.returncode, 3, result.stderr)
            check()

        with case.assertRaises(subprocess.CalledProcessError) as failed:
            repo._supervise(root, "publish", revision, home, command)
        case.assertEqual(failed.exception.returncode, 71)
        marker = root / repo.PENDING
        original = marker.read_bytes()
        with case.assertRaisesRegex(ValueError, "publication-pending"), case.hold():
            case.fail("interrupted publication admitted")
        case.assertEqual(marker.read_bytes(), original)
        case.assertTrue(case.jobs.maintenance_gate_idle(case.token))
        print("broker, publish, prune, nested authority and restart checks passed")


if __name__ == "__main__":
    main()
