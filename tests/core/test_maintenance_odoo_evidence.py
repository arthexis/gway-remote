"""Synthetic authenticated-channel boundary and disposable owner locks only."""
import fcntl
from pathlib import Path
from tempfile import TemporaryDirectory
import time
import unittest

from gway_remote import maintenance_odoo as m
from gway_remote import maintenance_odoo_evidence as e


class EvidenceTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name).resolve()
        self.ordered = ()
        ids = set()
        for role in sorted(m.LOCAL):
            path = root / role
            path.touch(mode=0o600)
            st = path.lstat()
            self.ordered += ((path, st, frozenset({role})),)
            ids.add((role, st.st_dev, st.st_ino))
        self.route = dict.fromkeys(("process", "service_generation", "loaded_executable",
                                    "tool_routes", "upstream_identity", "fallback_inventory"), "a"*64)
        self.pin = m.HelperPin("a"*64, "b"*64, e._route(self.route), "c"*64, m.LOCAL, frozenset(ids))
        self.owner = e.Authority("gway-999", "d"*24, "e"*40, "manual", "f"*32,
                                 ("node/gway-999/service/odoo",))
        self.deadline = time.monotonic_ns() + 10_000_000_000
        self.lease = self.deadline
        self.ledger = (tuple(x*64 for x in "cdef"),)
        self.index = m.index_digest(self.ledger)
        self.attested = {}
        self.alter = lambda row: None
        self.tamper = lambda row: None

    def fetch(self, role, nonce):
        clock = e._clock()
        auth = self.owner
        binding = dict(node=auth.node, verified_principal=auth.principal, sha=auth.revision,
                       source=auth.source, request_id=auth.request, repo="arthexis/odoo-gelectriic",
                       boot_id=clock.boot_id, lease_until_ns=self.lease)
        inventory = dict(inventory=self.pin.inventory, writers=sorted(m.LOCAL),
                         remote_upstream=True, local_database=False, local_filestore=False,
                         active_or_pending=False, complete=True, effect_index=self.index)
        value = dict(route=self.route, inventory=inventory, intent=self.ledger,
                     settlement=self.ledger)[role]
        row = dict(role=role, nonce=nonce, binding=binding, resources=auth.resources,
                   locks=m.broker._declaration_digest(sorted(self.pin.lock_ids)),
                   configured=self.pin.configured, selection=self.pin.selection,
                   observed_ns=clock.now_ns, value=value)
        self.alter(row)
        # Test double for an independently authenticated, role-bound digest.
        self.attested[role, nonce] = m.broker._declaration_digest(row)
        self.tamper(row)
        return row

    def scope(self):
        return e.supervised(self.pin, authority=self.owner, ordered=self.ordered,
                            configured=lambda: self.pin.configured, fetch=self.fetch,
                            authenticated_digest=lambda r, n: self.attested.pop((r, n)),
                            deadline_ns=self.deadline)

    def test_exclusion_during_each_read_and_unwind(self):
        def contend(row):
            for path, _, _ in self.ordered:
                with path.open() as f, self.assertRaises(BlockingIOError):
                    fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        self.alter = contend
        with self.scope() as read:
            self.assertIs(read()["backup_admitted"], False)
            self.assertFalse(self.attested)
        with self.assertRaises(ValueError):
            read()
        for path, _, _ in self.ordered:
            with path.open() as f:
                fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)

    def test_role_origin_or_nonce_substitution(self):
        for role in ("route", "inventory", "intent", "settlement"):
            def tamper(row):
                if row["role"] == role:
                    row["observed_ns"] += 1
            self.tamper = tamper
            with self.subTest(role=role), self.assertRaisesRegex(ValueError, "odoo-origin"), self.scope():
                self.fail()
        self.tamper = lambda row: None
        self.alter = lambda row: row.update(nonce="a"*64)
        with self.assertRaises(ValueError), self.scope():
            self.fail()

    def test_even_authenticated_claims_must_match_review(self):
        for field, value in (("verified_principal", "0"*24), ("boot_id", "other-boot"),
                             ("node", "gway-998"), ("request_id", "a"*32), ("lease_until_ns", 1)):
            self.alter = lambda row: row["binding"].update({field: value})
            with self.subTest(field=field), self.assertRaises(ValueError), self.scope():
                self.fail()
        for field, value in (("resources", ["node/gway-999"]), ("observed_ns", 1),
                             ("selection", "c"*64), ("locks", "b"*64), ("role", "intent")):
            self.alter = lambda row: row.update({field: value})
            with self.subTest(field=field), self.assertRaises(ValueError), self.scope():
                self.fail()

    def test_same_omission_in_both_indexes_and_route_drift(self):
        with self.assertRaisesRegex(ValueError, "checkpoint"), self.scope():
            self.ledger = ()
        self.ledger = (tuple(x*64 for x in "cdef"),)
        with self.assertRaisesRegex(ValueError, "scope"), self.scope():
            self.route["upstream_identity"] = "b"*64

    def test_partial_lock_acquisition_unwinds(self):
        with self.ordered[-1][0].open() as busy:
            fcntl.flock(busy, fcntl.LOCK_EX | fcntl.LOCK_NB)
            with self.assertRaises(BlockingIOError), self.scope():
                self.fail()
            with self.ordered[0][0].open() as first:
                fcntl.flock(first, fcntl.LOCK_EX | fcntl.LOCK_NB)
        self.assertFalse(self.attested)
