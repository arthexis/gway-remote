"""Check the LCD/Sound join with real held descriptors and synthetic rows."""

import fcntl
import os
import time
import unittest
from contextlib import nullcontext
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

from gway_remote import maintenance_lcd as lcd


class DisplayTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name).resolve()
        home = patch.object(Path, "home", return_value=self.home)
        home.start()
        self.addCleanup(home.stop)
        shared = self.home / ".local/state/gway-lcd-sound/deploy.lock"
        shared.parent.mkdir(parents=True)
        shared.touch(mode=0o600)
        self.shared = shared.open("rb")
        self.addCleanup(self.shared.close)
        fcntl.flock(self.shared, fcntl.LOCK_SH | fcntl.LOCK_NB)
        manager = self.home / "manager"
        manager.touch(mode=0o600)
        self.manager = manager.open("rb")
        self.addCleanup(self.manager.close)
        fcntl.flock(self.manager, fcntl.LOCK_EX | fcntl.LOCK_NB)
        self.release = self.home / ".local/share/gway-lcd-sound/releases" / ("b" * 12)
        self.release.mkdir(parents=True, mode=0o700)
        info, s, m = self.release.stat(), shared.stat(), manager.stat()
        self.pin = lcd.DisplayPin(
            "b" * 40,
            "c" * 64,
            (info.st_dev, info.st_ino, info.st_ctime_ns, info.st_mtime_ns),
            (os.major(s.st_dev), os.minor(s.st_dev), s.st_ino),
            (m.st_dev, m.st_ino),
            ("loaded", "inactive", "dead", "0", "0", ""),
        )
        self.repo = {
            "pins": {"lcd_sound": object()},
            "held": {"lcd_sound": (manager, self.manager.fileno(), m)},
            "deadline_ns": time.monotonic_ns() + 5_000_000_000,
        }
        upstream = patch.object(
            lcd,
            "with_repo",
            side_effect=lambda **kw: nullcontext(
                lambda: {"effects": "unverified", "backup_admitted": False}
            ),
        )
        upstream.start()
        self.addCleanup(upstream.stop)
        self.changes = {}

    def read(self, nonce):
        p = self.pin
        row = {
            "challenge": nonce,
            "sampled_ns": time.monotonic_ns(),
            "revision": p.revision,
            "payload_sha256": p.payload_sha256,
            "lock_identity": p.shared,
            "release_identity": p.release,
            "renderer": p.renderer,
            "activation_pending": False,
            "restart_pending": False,
            "writer_coverage": "unknown",
            "backup_admitted": False,
        }
        row.update(self.changes)
        return SimpleNamespace(**row)

    def scope(self):
        return lcd.with_display(pin=self.pin, reader=self.read, repo=self.repo)

    def test_recheck_and_exit(self):
        with self.scope() as sample:
            self.assertFalse(sample()["backup_admitted"])
        with self.assertRaises(ValueError):
            sample()

    def test_missing_or_unrelated_lock(self):
        for stream in (self.manager, self.shared):
            with self.subTest(fd=stream.fileno()), self.assertRaises(ValueError), self.scope():
                fcntl.flock(stream, fcntl.LOCK_UN)
            mode = fcntl.LOCK_SH if stream is self.shared else fcntl.LOCK_EX
            fcntl.flock(stream, mode | fcntl.LOCK_NB)

    def test_bad_observation(self):
        for key, value in (
            ("sampled_ns", 1),
            ("challenge", "stale"),
            ("activation_pending", True),
            ("restart_pending", None),
            ("renderer", ("loaded", "active", "running", "0", "7", "a" * 32)),
            ("lock_identity", (1, 1, 1)),
            ("revision", "f" * 40),
            ("payload_sha256", "d" * 64),
            ("backup_admitted", True),
        ):
            with self.subTest(key=key), self.assertRaises(ValueError):
                self.changes = {key: value}
                with self.scope():
                    self.fail()

    def test_active_renderer_cannot_be_pinned_idle(self):
        self.pin = replace(self.pin, renderer=("loaded", "active", "running", "0", "7", "a" * 32))
        with self.assertRaises(ValueError), self.scope():
            self.fail()

    def test_exception_inside_hold_invalidates_exit(self):
        with self.assertRaises(ValueError), self.scope() as sample:
            self.changes = {"restart_pending": True}
            with self.assertRaises(ValueError):
                sample()
            self.changes.clear()
