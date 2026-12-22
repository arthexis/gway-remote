"""Regression checks for the single interrupted 823 publication."""
from contextlib import closing
import hashlib
from pathlib import Path
import sqlite3
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from gway_remote import android_rc_precreate as r
from gway_remote import android_rc_external_promotion as p


class PreCreateTests(unittest.TestCase):
    def test_exact_receipt_only(self):
        with patch.object(r, "_receipt") as receipt, patch.multiple(
                r, COMMAND_HASH=hashlib.sha256(b"cmd").hexdigest(),
                OUTPUT_HASH=hashlib.sha256(b"trace").hexdigest()):
            for key in r.EXPECTED:
                self.assertFalse(r.proven_before_create({**r.EXPECTED, key: None}))
            receipt.assert_not_called()
            for row in (None, ("other", b"trace"), ("cmd", b"other")):
                receipt.return_value = row
                self.assertFalse(r.proven_before_create(r.EXPECTED))
            receipt.return_value = ("cmd", b"trace")
            self.assertTrue(r.proven_before_create(r.EXPECTED))

    def test_claim_survives_restart(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(r, "proven_before_create") as proof:
            path = Path(tmp) / "test.db"
            with closing(sqlite3.connect(path)) as db:
                proof.return_value = False
                with self.assertRaisesRegex(ValueError, "receipt_unverified"):
                    r.claim_once(SimpleNamespace(db=db), r.EXPECTED)
                proof.return_value = True
                r.claim_once(SimpleNamespace(db=db), r.EXPECTED)
            with closing(sqlite3.connect(path)) as db:
                with self.assertRaisesRegex(ValueError, "already_claimed"):
                    r.claim_once(SimpleNamespace(db=db), r.EXPECTED)

    def test_existing_tag_blocks_recovery(self):
        gate = Mock()
        gate.gh.return_value = '[{"ref":"refs/tags/android-v0.2.823"}]'
        with self.assertRaisesRegex(ValueError, "tag_present"):
            p.verify_tag(gate, r.EXPECTED, required=False, absent=True)
