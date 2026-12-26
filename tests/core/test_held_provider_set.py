"""Only disposable state and synthetic witnesses. No provider execution."""
from contextlib import contextmanager
from dataclasses import replace
import fcntl
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import time
import unittest
from unittest.mock import patch

from gway_remote import mcp_deployment_broker as broker
from gway_remote.mcp_source_registry import SourceRegistration
from tests.support.held_provider_set import (
    ODOO_LOCAL, ODOO_NATIVE, OUTSTANDING, OdooScope, Owner, integrated, registration_pins,
)


class HeldSetTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.state = self.root / "broker"
        self.state.mkdir(mode=0o700)
        self.jobs = broker.Jobs(self.root / "jobs.db")
        self.token = "a"*32
        self.assertTrue(self.jobs.try_freeze_idle_for_maintenance(self.token))
        self.registry = self.lock("registry")
        self.boot = "fixture-boot"
        self.deadline = time.monotonic_ns() + 25_000_000_000
        writers = {
            "repo": ("stage", "publish", "prune"),
            "lcd_sound": ("activate", "renderer", "installer", "prune"),
            "agentops": ("dispatch", "background", "leases", "release"),
            "aeon_score": ("queue", "render", "upgrade"),
            "odoo": ODOO_LOCAL,
        }
        self.sources = [SourceRegistration(n, "a"*40, "/"+n, ("/"+n,), "owner", True)
                        for n in writers]
        self.pins = registration_pins(lambda: self.sources)
        self.plan, self.contexts, self.effects, self.opened = {}, {}, {}, {}
        self.order = []
        for name, roles in writers.items():
            keys = {"agentops": ("dispatch", "background", "release"),
                    "aeon_score": ("admission", "render")}.get(name, ("deployment",))
            locks = tuple((*self.lock(name+key), "READ" if name == "lcd_sound" else "WRITE")
                          for key in keys)
            self.plan[name] = Owner(self.pins[name], os.geteuid(), frozenset(roles), locks, "gen1")
            self.contexts[name] = lambda n=name: self.context(n)
            self.effects[name] = {w: dict.fromkeys(OUTSTANDING, False) for w in roles}

        self.observed = OdooScope("selection", "route", "runner", True, True, False, False)
        self.plan["odoo"] = replace(self.plan["odoo"], odoo_scope=replace(self.observed))

    def lock(self, name):
        path = self.root / name
        path.touch(mode=0o600)
        return path, path.lstat()

    @contextmanager
    def context(self, name):
        files = []
        try:
            self.order.append(name)
            for path, _, mode in self.plan[name].locks:
                stream = path.open()
                files.append(stream)
                self.opened[path] = stream
                kind = fcntl.LOCK_SH if mode == "READ" else fcntl.LOCK_EX
                fcntl.flock(stream, kind | fcntl.LOCK_NB)
            yield lambda challenge: self.read(name, challenge)
        finally:
            for stream in reversed(files):
                stream.close()
            self.order.append("-"+name)

    def read(self, name, challenge):
        row = dict(owner=name, challenge=challenge, registration=self.pins[name],
                    uid=os.geteuid(), boot=self.boot, generation="gen1", writers=self.effects[name])
        if name == "odoo":
            row["scope"] = self.observed
        return row

    def scope(self):
        return integrated(self.state, self.jobs, self.token, self.registry, self.plan, self.contexts,
                          discover=lambda: self.sources, boot=lambda: self.boot, deadline_ns=self.deadline)

    def test_repeated_complete_fixture_does_not_clear_history(self):
        for i in range(28):
            key = f"{i:032x}"
            row = {"request_id": key, "state": "accepted" if not i else "succeeded"}
            path = self.state / ("request-"+key+".json")
            path.write_text(json.dumps(row))
            path.chmod(0o600)
        before = {p: p.read_bytes() for p in self.state.iterdir()}
        for _ in range(2):
            self.order.clear()
            with self.scope() as sample:
                self.assertEqual(sample(), {"fixture_owners": 5, "backup_admitted": False})
                self.assertFalse(broker.maintenance_broker_idle(
                    self.token, jobs=self.jobs, state_dir=self.state))
                for path in [self.registry[0], *self.opened]:
                    with path.open() as f, self.assertRaises(BlockingIOError):
                        fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
            self.assertEqual(self.order, sorted(self.plan) + ["-"+n for n in sorted(self.plan, reverse=True)])
            self.assertEqual(before, {p: p.read_bytes() for p in self.state.iterdir()})
            with self.assertRaises(ValueError):
                sample()

    def test_partial_reports_and_replay_are_not_positive_evidence(self):
        for row in ({"pending": None, "staging": 0, "backup_admitted": False},
                    {"writer_coverage": "unknown"}, {"durable_effects": "unknown"},
                    {"external_coverage": "unverified"}, None):
            with patch.object(self, "read", return_value=row), self.assertRaises(ValueError), self.scope():
                self.fail()
        with self.assertRaises(ValueError), self.scope() as sample:
            with patch.object(self, "read", return_value=self.read("aeon_score", "stale")):
                with self.assertRaises(ValueError):
                    sample()
            # Even if the caller swallows the error, normal exit must fail.

    def test_all_effects_fail_closed(self):
        row = self.effects["agentops"]["background"]
        for field in OUTSTANDING:
            with self.subTest(field=field), patch.dict(row, {field: None}), self.assertRaises(ValueError), self.scope():
                self.fail()
        with self.assertRaises(ValueError), self.scope():
            self.effects["odoo"]["receipts"]["inconsistent_source"] = True

    def test_helper_requires_every_local_writer_and_settled_remote_effects(self):
        owner = self.plan["odoo"]
        for role in ODOO_LOCAL:
            with self.subTest(role=role):
                with self.assertRaises(ValueError), self.scope():
                    self.effects["odoo"][role]["pending_work"] = None
                self.effects["odoo"][role]["pending_work"] = False
                # Even matching reader and plan omissions are insufficient.
                self.plan["odoo"] = replace(owner, writers=owner.writers - {role})
                with patch.dict(self.effects["odoo"]):
                    del self.effects["odoo"][role]
                    with self.assertRaises(ValueError), self.scope():
                        self.fail()
                self.plan["odoo"] = owner

    def test_helper_blocks_missing_or_changed_inventory_during_hold(self):
        initial = self.observed
        for change in ({"complete": False}, {"local_database": 0}, {"remote_upstream": None},
                       {"remote_upstream": False}, {"local_database": True}, {"local_filestore": True},
                       {"local_database": True, "local_filestore": True},
                       {"route": "other"}, {"deployment": "other"}, {"selection": "other"}):
            with self.subTest(change=change), self.assertRaises(ValueError), self.scope():
                self.observed = replace(initial, **change)
            self.observed = initial
        with self.assertRaises(ValueError), self.scope():
            self.observed = None

    def test_native_storage_still_requires_both_boundaries_and_migrations(self):
        self.observed = replace(self.observed, local_database=True, local_filestore=True,
                                remote_upstream=False)
        owner = replace(self.plan["odoo"], odoo_scope=replace(self.observed))
        self.plan["odoo"] = owner
        with self.assertRaises(ValueError), self.scope():
            self.fail()
        self.plan["odoo"] = replace(owner, writers=owner.writers | ODOO_NATIVE)
        for role in ODOO_NATIVE:
            self.effects["odoo"][role] = dict.fromkeys(OUTSTANDING, False)
        with self.scope() as sample:
            self.assertFalse(sample()["backup_admitted"])
        for role in ODOO_NATIVE:
            with self.subTest(role=role), self.assertRaises(ValueError), self.scope():
                self.effects["odoo"][role]["inconsistent_source"] = True
            self.effects["odoo"][role]["inconsistent_source"] = False

    def test_registry_and_coverage_must_be_exact(self):
        with self.assertRaises(ValueError), self.scope():
            self.sources.append(self.sources[0])
        self.sources.pop()
        with self.assertRaises(ValueError), self.scope():
            self.effects["repo"]["external"] = {}
        self.effects["repo"].pop("external")
        with self.assertRaises(ValueError), self.scope():
            self.effects["lcd_sound"].pop("installer")
        del self.contexts["aeon_score"]
        with self.assertRaises(ValueError), self.scope():
            self.fail()

    def test_unlock_without_replacement_and_changed_boot(self):
        with self.assertRaisesRegex(ValueError, "exclusion lost"), self.scope():
            fcntl.flock(next(iter(self.opened.values())), fcntl.LOCK_UN)
        with self.assertRaisesRegex(ValueError, "boot changed"), self.scope():
            self.boot = "restarted"

    def test_reader_cannot_suppress_failure_during_unwind(self):
        @contextmanager
        def suppress():
            with self.context("repo") as read:
                try:
                    yield read
                except ValueError:
                    pass

        self.contexts["repo"] = suppress
        with self.assertRaisesRegex(ValueError, "suppressed"), self.scope():
            self.effects["repo"]["publish"]["activation"] = True

    def test_identity_change_or_lost_gate_blocks_even_with_clear_effects(self):
        read = self.read
        for field, value in (("generation", "other"), ("uid", -1), ("registration", "other")):
            def changed(name, challenge):
                return {**read(name, challenge), field: value}
            with self.subTest(field=field), patch.object(self, "read", changed), self.assertRaises(ValueError), self.scope():
                self.fail()
        with self.assertRaises(ValueError), self.scope():
            self.jobs.thaw_admission(self.token)

    def test_timeout_and_changed_identity(self):
        with patch("tests.support.held_provider_set.time.monotonic_ns", return_value=self.deadline):
            with self.assertRaises(ValueError), self.scope():
                self.fail()
        with self.assertRaises(ValueError), self.scope():
            path = self.plan["repo"].locks[0][0]
            path.unlink()
            path.touch(mode=0o600)

    def test_partial_acquisition_unwinds_and_double_ownership_fails(self):
        path = self.plan["repo"].locks[0][0]
        with path.open() as other:
            fcntl.flock(other, fcntl.LOCK_EX)
            with self.assertRaises(BlockingIOError), self.scope():
                self.fail()
        self.assertTrue(all(f.closed for f in self.opened.values()))
        self.plan["repo"] = replace(self.plan["repo"], locks=self.plan["odoo"].locks)
        with self.assertRaises(ValueError), self.scope():
            self.fail()
