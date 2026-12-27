"""Appliance acceptance for the pinned LCD Sound lifecycle."""
from contextlib import contextmanager
import fcntl
from pathlib import Path
import subprocess
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from gway_remote import lcd_sound_deploy as lcd


class LcdConvergenceTests(unittest.TestCase):
    sha = "a" * 40
    old = "b" * 40

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name)
        self.root = self.home / ".local/share/gway-lcd-sound"
        self.target = self.root / "checkouts" / self.sha
        self.root.mkdir(parents=True)
        self.env = {"XDG_RUNTIME_DIR": "/run/user/1000"}

    def provider(self, revision, pin):
        executable = str(self.root / "mcp-releases" / revision / "scripts/gway/lcd-sound-mcp")
        checkout = self.root / "checkouts" / pin
        return SimpleNamespace(source_id="lcd_sound", enabled=True, revision=revision,
                               executable=executable, argv=(executable,),
                               deployment=dict(schema=1, revision=pin, checkout=str(checkout),
                                               runner=str(checkout / "broker-deploy.sh")))

    @contextmanager
    def owner_lock(self, home):
        with (home / "owner.lock").open("a") as stream:
            fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
            yield

    def deploy(self, before, after, pids, failure=None, drift=False):
        player = self.home / "sound"

        def promote(sha):
            # Reopen the lock just as the independently privileged helper does.
            with self.owner_lock(self.home):
                release = self.root / "releases" / sha[:12]
                source = release / "scripts/gway/sound.sh"
                source.parent.mkdir(parents=True)
                source.touch()
                current = self.root / "current"
                if not current.is_symlink():
                    current.symlink_to(release)
                player.symlink_to(source)
                return "fixture"

        with patch.object(Path, "home", return_value=self.home), \
             patch.object(lcd.runpy, "run_path", return_value={"owner_lock": self.owner_lock}), \
             patch.object(lcd, "_checkout", return_value=self.target), \
             patch.object(lcd, "discover_installed_providers", side_effect=[before, after, [] if drift else after]), \
             patch.object(lcd, "_renderer", side_effect=pids + pids[-1:]), \
             patch.object(lcd, "PLAYER", player), \
             patch.object(lcd, "promote", side_effect=promote) as self.promote, \
             patch.object(subprocess, "run", side_effect=failure) as self.run_step:
            lcd.converge(self.home, self.sha, self.env)

    def test_upgrade_uses_broker_and_verifies_with_persistent_checkout(self):
        self.deploy([self.provider(self.old, self.old)], [self.provider(self.sha, self.sha)], [123, 456])
        commands = [call.args[0] for call in self.run_step.call_args_list]
        self.assertEqual(commands[0], ["/bin/sh", str(self.target / "broker-deploy.sh")])
        self.assertEqual(commands[1], ["/bin/sh", str(self.target / "deploy.sh"), "--verify"])
        self.assertTrue(all(call.kwargs["check"] for call in self.run_step.call_args_list))
        self.promote.assert_called_once_with(self.sha)

    def test_publication_handoff_detects_provider_drift(self):
        pins = [self.provider(self.sha, self.sha)]
        with self.assertRaisesRegex(RuntimeError, "changed during public sound promotion"):
            self.deploy(pins, pins, [123, 456], drift=True)
        self.promote.assert_called_once_with(self.sha)

    def test_same_release_can_repair_pins_without_restarting(self):
        (self.root / "current").symlink_to(self.root / "releases" / self.sha[:12])
        self.deploy([self.provider(self.old, self.old)], [self.provider(self.sha, self.sha)], [123, 123])
        self.promote.assert_called_once_with(self.sha)

    def test_local_only_does_not_publish_or_start_renderer(self):
        self.deploy([], [], [None, None])
        self.assertEqual(self.run_step.call_args_list[0].args[0], ["/bin/sh", str(self.target / "deploy.sh")])
        self.promote.assert_called_once_with(self.sha)

    def test_no_broker_grant_blocks_publication(self):
        provider = self.provider(self.old, self.old)
        provider.deployment = None
        with self.assertRaises(RuntimeError):
            self.deploy([provider], [], [])
        self.run_step.assert_not_called()

    def test_mismatched_paths_block_publication(self):
        provider = self.provider(self.old, self.old)
        provider.deployment["runner"] = "/tmp/other"
        with self.assertRaises(RuntimeError):
            self.deploy([provider], [], [])
        self.run_step.assert_not_called()

    def test_either_stale_pin_or_missing_provider_blocks_success(self):
        for after in ([], [self.provider(self.old, self.sha)], [self.provider(self.sha, self.old)]):
            with self.subTest(after=after), self.assertRaises(RuntimeError):
                self.deploy([self.provider(self.old, self.old)], after, [123, 456])
            self.promote.assert_not_called()

    def test_lost_or_stale_renderer_blocks_success(self):
        for pids in ([123, 123], [123, None], [None, 456]):
            with self.subTest(pids=pids), self.assertRaises(RuntimeError):
                self.deploy([], [], pids)
            self.promote.assert_not_called()

    def test_failed_publication_or_verification_stops_promotion(self):
        error = subprocess.CalledProcessError(1, "deploy")
        for steps in ([error], [None, error]):
            with self.subTest(steps=steps), self.assertRaises(subprocess.CalledProcessError):
                self.deploy([self.provider(self.old, self.old)], [], [123], steps)
            self.promote.assert_not_called()

    def test_renderer_requires_a_stable_active_process_or_inactive_unit(self):
        with patch.object(subprocess, "check_output", side_effect=[
                "MainPID=7\nActiveState=active\n", "ActiveState=inactive\nMainPID=0\nKillMode=control-group\n",
                "ActiveState=failed\nMainPID=0\n", "ActiveState=active\nMainPID=0\n"]):
            with self.assertRaises(RuntimeError):
                lcd._renderer(self.env)
            self.assertIsNone(lcd._renderer(self.env))
            for _ in range(2):
                with self.assertRaises(RuntimeError):
                    lcd._renderer(self.env)

    def test_checkout_is_detached_reusable_and_never_repairs_dirty_files(self):
        source = self.home / "source"
        source.mkdir()

        def git(*args):
            return subprocess.check_output(["git", *args], cwd=source, text=True).strip()

        git("init", "-q")
        (source / "deploy.sh").write_text("true\n")
        git("add", "deploy.sh")
        git("-c", "commit.gpgSign=false", "-c", "user.name=Test", "-c", "user.email=test@example.invalid", "commit", "-qm", "fixture")
        sha = git("rev-parse", "HEAD")
        target = lcd._checkout(source, self.root, sha)
        self.assertEqual(target, self.root / "checkouts" / sha)
        self.assertEqual(lcd._checkout(source, self.root, sha), target)
        (target / "deploy.sh").write_text("changed")
        with self.assertRaises(RuntimeError):
            lcd._checkout(source, self.root, sha)
        self.assertEqual((target / "deploy.sh").read_text(), "changed")
