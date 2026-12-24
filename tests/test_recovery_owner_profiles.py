"""Disposable, offline owner contracts. No service or node dependencies."""
import hashlib
import io
from pathlib import Path
import runpy
import unittest


def profile(name):
    return runpy.run_path(str(Path(__file__).resolve().parents[1] /
                              "recovery" / ("group-" + name + ".py")))


KEY = "a" * 64
REMOTE = profile("remote-continuation")
ART = profile("artifact-recovery")


class RecoveryOwners(unittest.TestCase):
    def test_claims(self):
        name, members, deps, _ = REMOTE["build_authorities"]()
        self.assertEqual(name, "remote-continuation")
        self.assertEqual(deps, ("system-rebuild",))
        self.assertEqual(set(members), {"remote-jobs", "executor-jobs", "remote-receipts"})
        name, members, deps, _ = ART["build_authorities"]()
        self.assertEqual(name, "artifact-recovery")
        self.assertIn("remote-continuation", deps)
        self.assertEqual(set(members), {"desktop-index", "desktop-blobs"})

    def test_pending_requires_explicit_selection(self):
        plan = REMOTE["restart_plan"]
        self.assertEqual(plan([(KEY, "pending")], [])["resume"], [])
        self.assertEqual(plan([(KEY, "pending")], [KEY])["resume"], [KEY])
        for state in ("active", "terminal", "uncertain", "unknown"):
            self.assertRaises(ValueError, plan, [(KEY, state)], [KEY])

    def test_no_repeated_or_missing_jobs(self):
        plan = REMOTE["restart_plan"]
        self.assertRaises(ValueError, plan, [(KEY, "pending")] * 2, [])
        self.assertRaises(ValueError, plan, [(KEY, "pending")], [KEY, KEY])
        self.assertRaises(ValueError, plan, [], [KEY])

    def test_payload_roundtrip(self):
        data = b"x" * 1048577
        index = {KEY: hashlib.sha256(data).hexdigest()}
        measure = ART["measure_payloads"]
        self.assertEqual(measure(index, [(KEY, io.BytesIO(data))]), index)
        for items in ([], [(KEY, io.BytesIO(b"wrong"))],
                      [(KEY, io.BytesIO(data))] * 2, [("b" * 64, io.BytesIO(data))]):
            self.assertRaises(ValueError, measure, index, items)

    def test_registration_drift(self):
        from unittest.mock import Mock

        rules = Mock()
        rules.require.side_effect = self.assertTrue
        jobs = REMOTE["restart_plan"]([], [])
        row = {"remote-jobs": jobs, "executor-jobs": jobs,
               "deployment_receipts": {}, "registration": KEY}
        verify = REMOTE["verify_roundtrip"]
        verify(rules, row, row.copy())
        self.assertRaises(AssertionError, verify, rules, row, dict(row, registration="b" * 64))
