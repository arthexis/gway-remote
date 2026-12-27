"""Exercise production release emitters and held rehearsal on disposable state."""
from dataclasses import asdict
import json
import os
import subprocess
import sys
from unittest.mock import patch

from tests.support.legacy_box import box_rehearsal as r
from gway_remote.mcp_source_registry import SourceRegistration
from tests.core.test_box_capture_scope import identity
from tests.core.test_box_rehearsal import Rehearsal


def executable(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("#!/bin/sh\nexit 84\n")
    path.chmod(0o700)
    return str(path)


def main():
    from gway_agent_ops import release_state, release_retention
    from gway_repo import release_guard
    import release_preflight as lcd

    owner = Rehearsal("test_success")
    try:
        owner.setUp()
        home = owner.case.state.parent
        agent = home / ".local/share/gway-agent-ops"
        repo = home / ".local/share/gway-repo"
        current, previous, old = ("a"*40, "b"*40, "c"*40)
        releases = agent / "releases"
        for rev in (current, previous, old):
            executable(releases / rev / "bin/agent")
        executable(releases / current / "bin/agent-mcp")
        (agent / "current").symlink_to(releases / current)
        (agent / "previous").symlink_to(releases / previous)
        entry = home / ".local/bin/agent"
        entry.parent.mkdir()
        entry.symlink_to(releases / current / "bin/agent")

        def prepare():
            with release_state.locked(home):
                release_state.write_history(agent, [
                    dict(sha=rev, identity=identity(releases / rev))
                    for rev in (old, previous, current)])

        prepare()
        report = release_retention.prune(home=home, apply=True)
        owner.assertEqual(report["deleted"], [old])
        (repo / "releases").mkdir(parents=True, mode=0o700)
        repo.chmod(0o700)
        with release_guard.writer(repo, "stage", current):
            target = repo / "releases" / current
            target.mkdir(mode=0o700)
            repo_exe = executable(target / "bin/gway-repo-mcp")
        screen = home / ".local/state/gway-lcd-sound"
        screen.mkdir(mode=0o700)
        (screen / "deploy.lock").touch(mode=0o600)
        target = home / ".local/share/gway-lcd-sound/mcp-releases" / current
        files = {}
        for name in lcd.MCP_REQUIRED:
            executable(target / name)
            files[name] = ((target / name).read_bytes(), 0o700)
        (target / lcd.MCP_MARKER).write_bytes(lcd.mcp_digest(files).encode())
        owner.spec["native"] = []
        for app, root, path in (("agentops", agent, str(agent / "current/bin/agent-mcp")),
                                ("repo", repo, repo_exe),
                                ("lcd_sound", screen, str(target / "scripts/gway/lcd-sound-mcp"))):
            operation = "publisher:" + app
            owner.spec["native"].append(operation)
            lock = root / ("deploy.lock" if app == "lcd_sound" else ".deploy.lock")
            owner.spec["writers"].append(dict(operation=operation, resource="@base", kind="publish",
                                                lock=str(lock), identity=identity(lock)))
            owner.case.sources.append(SourceRegistration(app, current, path, (path,), "owner", True))
        owner.spec["registry"] = r.digest([asdict(s) for s in sorted(
            owner.case.sources, key=lambda item: item.source_id)])

        owner.spec["sequences"] = {}
        for component, directory_root in [("agentops", agent), ("repo", repo)]:
            sequence_path = directory_root / ".release-events-v1"
            raw_sequence = sequence_path.read_bytes()
            owner.spec["sequences"]["publisher:" + component] = dict(
                identity=list(identity(sequence_path)), events=len(raw_sequence.splitlines()),
                generation=json.loads(raw_sequence.splitlines()[0])["generation"], tip=r.sha(raw_sequence))
        registry = home / "registry"
        registry.mkdir(mode=0o700)
        hold = r.publication_hold

        def registration(path, **_):
            if path.name == ".agentops-publication-returned":
                raw = registration(registry / "agentops.json")
                return json.dumps(dict(schema=1, revision=current, nonce="a"*32,
                                       directory=identity(registry), manifest_sha256=r.sha(raw))).encode()
            return json.dumps(dict(source_id=path.stem, revision=current)).encode()

        def verify():
            with owner.assertRaises(BlockingIOError):
                release_retention.prune(home=home, apply=True)
            with owner.assertRaises(BlockingIOError), release_guard.writer(repo, "stage", old):
                owner.fail("concurrent writer")
            return owner.spec["writers"]

        with patch.dict(os.environ, HOME=str(home)), patch.object(r, "REGISTRY", registry), \
                patch.object(r, "publication_hold", side_effect=lambda path, uid: hold(path, os.getuid())), \
                patch.object(r, "protected", side_effect=registration):
            owner.pair(verify)
            owner.free()
            for key, wrong in (("tip", "0"*64), ("generation", "f"*64), ("events", 4)):
                with patch.dict(owner.spec["sequences"]["publisher:repo"], {key: wrong}), \
                        owner.assertRaisesRegex(ValueError, "release-unverified"):
                    owner.pair(verify)
                owner.free()
            print("Held Repo and AgentOps sequence pins rejected replay, tip drift and missing events")
            sound = target / "scripts/gway/sound.sh"
            content = sound.read_bytes()
            sound.write_bytes(b"invalid")
            with owner.assertRaisesRegex(ValueError, "release-unverified"):
                owner.pair(verify)
            owner.free()
            sound.write_bytes(content)
            interrupted = """from gway_agent_ops import release_retention as prune
import os
import sys
sys.addaudithook(lambda event, args: os._exit(75) if event == "shutil.rmtree" else None)
prune.prune(apply=True)
"""
            executable(releases / old / "bin/agent")
            prepare()
            result = subprocess.run([sys.executable, "-B", "-c", interrupted], timeout=10)
            owner.assertEqual(result.returncode, 75)
            pending, = agent.glob(".release-effect-pending-*")
            raw = pending.read_bytes()
            with owner.assertRaisesRegex(ValueError, "publication-pending"):
                owner.pair(verify)
            owner.free()
            owner.assertEqual(pending.read_bytes(), raw)
        print("actual AgentOps prune, Repo stage, LCD digest and tamper, publication exclusion, crash and thaw passed")
    finally:
        owner.doCleanups()


if __name__ == "__main__":
    main()
