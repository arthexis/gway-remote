"""Remote/owner deployment boundary for issue #306."""
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from gway_remote import __main__ as remote


class AgentOpsOwnerDelegationTests(unittest.TestCase):
    def test_delegates_to_canonical_owner_installer_and_verifies_installed_sha(self):
        sha = "a" * 40
        calls = []
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            root = home / ".local/share/gway-agent-ops/releases" / sha / "bin"
            root.mkdir(parents=True)
            for name in ("agent", "agent-mcp"):
                executable = root / name
                executable.write_text("#!/bin/sh\nexit 0\n")
                executable.chmod(0o700)
            (root.parents[2] / "current").symlink_to(root.parent)
            entry = home / ".local/bin/agent"
            entry.parent.mkdir(parents=True)
            entry.symlink_to(root / "agent")
            def run(argv, **kwargs):
                calls.append(argv)
                if argv[:2] == ["git", "clone"]:
                    (Path(argv[-1]) / "deploy.sh").parent.mkdir(parents=True)
                    (Path(argv[-1]) / "deploy.sh").write_text("#!/bin/sh\nexit 0\n")
                return subprocess.CompletedProcess(argv, 0)
            with patch.object(remote.Path, "home", return_value=home), \
                 patch.object(remote.subprocess, "run", side_effect=run), \
                 patch.object(remote.subprocess, "check_output", return_value=sha+"\n"):
                remote.deploy_agent_ops(sha)
        self.assertTrue(any(args[:2] == ["sh", "./deploy.sh"] and
                            args[-2:] == ["--expected-sha", sha] for args in calls))
        self.assertFalse(any(args[:3] == ["python", "-m", "venv"] for args in calls))

    def test_active_pointer_and_provider_must_match_the_installed_cli(self):
        sha = "a" * 40
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            root = home / ".local/share/gway-agent-ops"
            expected = root / "releases" / sha
            old = root / "releases" / ("b" * 40)
            (expected / "bin").mkdir(parents=True)
            old.mkdir()
            entry = home / ".local/bin/agent"
            entry.parent.mkdir()
            entry.symlink_to(expected / "bin/agent")
            for name in ("agent", "agent-mcp"):
                executable = expected / "bin" / name
                executable.touch(mode=0o700)
            current = root / "current"
            current.symlink_to(old)
            with self.assertRaisesRegex(RuntimeError, "active release does not match"):
                remote._verify_agent_ops_release(sha, home)
            current.unlink()
            current.symlink_to(expected)
            provider = expected / "bin/agent-mcp"
            provider.unlink()
            provider.symlink_to(expected / "bin/agent")
            with self.assertRaisesRegex(RuntimeError, "lacks a verified executable"):
                remote._verify_agent_ops_release(sha, home)

    def test_final_fence_runs_after_checkout_and_before_owner_installer(self):
        sha = "a" * 40
        calls = []

        def run(argv, **kwargs):
            calls.append(argv[:2])
            if argv[:2] == ["git", "clone"]:
                (Path(argv[-1]) / "deploy.sh").parent.mkdir(parents=True)
                (Path(argv[-1]) / "deploy.sh").touch()
            return subprocess.CompletedProcess(argv, 0)

        def fence():
            self.assertEqual(calls, [["git", "clone"], ["git", "-C"]])
            raise RuntimeError("superseded")

        with patch.object(remote.subprocess, "run", side_effect=run), \
             patch.object(remote.subprocess, "check_output", return_value=sha+"\n"):
            with self.assertRaisesRegex(RuntimeError, "superseded"):
                remote.deploy_agent_ops(sha, before_install=fence)
        self.assertEqual(calls, [["git", "clone"], ["git", "-C"]])

    def test_missing_owner_wrapper_fails_closed(self):
        sha = "a" * 40
        def run(argv, **kwargs):
            return subprocess.CompletedProcess(argv, 0)
        with patch.object(remote.subprocess, "run", side_effect=run), \
             patch.object(remote.subprocess, "check_output", return_value=sha+"\n"):
            with self.assertRaises(RuntimeError):
                remote.deploy_agent_ops(sha)


if __name__ == "__main__":
    unittest.main()
