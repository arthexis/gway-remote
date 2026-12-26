"""Disposable descriptors and source registrations. No service or upstream."""
from dataclasses import replace
import fcntl
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import time
import unittest
from unittest.mock import patch

from gway_remote import maintenance_odoo as m
from gway_remote.mcp_source_registry import SourceRegistration


class HelperTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.locks = {}
        for role in m.LOCAL:
            p = self.root / role
            p.touch(mode=0o600)
            f = p.open()
            self.addCleanup(f.close)
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
            self.locks[role] = p, f.fileno(), p.lstat()
        ids = frozenset((k, s.st_dev, s.st_ino) for k, (_, _, s) in self.locks.items())
        self.pin = m.HelperPin("a"*64, "b"*64, "c"*64, "d"*64, m.LOCAL, ids)
        self.observation = m.Inventory("a"*64, "c"*64, "d"*64, m.LOCAL, True, False, False, False, True)
        self.original = self.observation
        self.index = (tuple(x*64 for x in "abcd"),)

    def scope(self, **kwargs):
        params = dict(locks=self.locks, configured=lambda: "b"*64,
                      inventory=lambda c: (c, self.observation),
                      effects=lambda c: (c, self.index), receipts=lambda c: (c, self.index),
                      deadline_ns=time.monotonic_ns() + 5_000_000_000)
        return m.observe_helper(self.pin, **{**params, **kwargs})

    def test_held_checks_never_grant_permission_or_release_descriptors(self):
        with self.scope() as sample:
            self.assertEqual(sample(), {"backup_admitted": False, "external_coverage": "unverified"})
        with self.assertRaises(ValueError):
            sample()
        for path, _, _ in self.locks.values():
            with path.open() as f, self.assertRaises(BlockingIOError):
                fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)

    def test_scope_and_route_cannot_be_inferred(self):
        for name, value in dict(selection="e"*64, effective="a"*64, inventory="b"*64,
                                writers=m.LOCAL-{"cli"}, remote_upstream=None,
                                local_database=0, local_filestore=True,
                                active_or_pending=True, complete=False).items():
            with self.subTest(name=name), self.assertRaises(ValueError), self.scope():
                self.observation = replace(self.observation, **{name: value})
            self.observation = self.original

    def test_unresolved_or_changed_receipts(self):
        for rows in (None, (), self.index*2, (("b"*64, *self.index[0][1:]),),
                     ((*self.index[0][:-1], "f"*64),)):
            with self.subTest(rows=rows), self.assertRaises(ValueError):
                m.reconcile(self.index, rows)
        with self.assertRaises(ValueError), self.scope() as sample:
            self.index = ()
            with self.assertRaises(ValueError):
                sample()

    def test_stale_or_racing_samples(self):
        for args in (dict(inventory=lambda _: ("old", self.observation)),
                     dict(configured=lambda: "e"*64), dict(deadline_ns=0)):
            with self.assertRaises(ValueError), self.scope(**args):
                self.fail()
        def race(challenge):
            old, self.index = self.index, ()
            return challenge, old
        with self.assertRaises(ValueError), self.scope(receipts=race):
            self.fail()

    def test_writer_lost_or_replaced(self):
        with self.assertRaises(ValueError), self.scope():
            fcntl.flock(self.locks["cli"][1], fcntl.LOCK_UN)
        fcntl.flock(self.locks["cli"][1], fcntl.LOCK_EX | fcntl.LOCK_NB)
        with self.assertRaises(ValueError), self.scope():
            path = self.locks["publish"][0]
            path.unlink()
            path.touch(mode=0o600)

    def test_reader_does_not_invalidate_itself_by_access_time(self):
        path = self.root / "script"
        path.write_bytes(b"sample")
        path.chmod(0o700)
        os.utime(path, (1, 2))
        self.assertEqual(m._file(path), m._file(path))

    def test_declared_writer_cannot_borrow_an_unrelated_lock(self):
        wrong = dict(self.locks, cli=self.locks["jobs"])
        with self.assertRaises(ValueError), self.scope(locks=wrong):
            self.fail()
        with self.assertRaises(ValueError), self.scope(locks={}):
            self.fail()

    def test_distinct_installed_gateway_and_deployment_pins(self):
        for name in ("gateway", "installed", "runner"):
            p = self.root / (name + "-bin")
            p.write_bytes(b"not executable code")
            p.chmod(0o700)
        def registration(name, sha, deployment=None):
            path = str(self.root / (name + "-bin"))
            return SourceRegistration("odoo", sha*40, path, (path,), "owner", True, deployment)
        declaration = dict(schema=1, checkout=str(self.root),
                           runner=str(self.root / "runner-bin"), revision="c"*40)
        installed = registration("installed", "a", declaration)
        gateway = registration("gateway", "b")
        def inspect():
            return m.configured_binding("/etc/gway-mcp-gateway/sources.json", "f"*64)
        with patch.object(m, "discover_installed_providers", return_value=(installed,)), \
                patch.object(m, "load_source_policy", return_value=((gateway,), {})) as policy:
            before = inspect()
            self.assertTrue(m.digest(before))
            (self.root / "runner-bin").write_bytes(b"changed")
            self.assertNotEqual(before, inspect())
            after = inspect()
            policy.return_value = ((replace(gateway, revision="d"*40),), {})
            self.assertNotEqual(after, inspect())
            policy.return_value = ((gateway, gateway), {})
            with self.assertRaises(ValueError):
                inspect()
