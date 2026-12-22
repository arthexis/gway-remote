"""No real credentials, remote systems or one-use dispatch."""
import contextlib
import io
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import Mock, patch

from gway_remote import bearer_renewal_execute as scheduler
from gway_remote import bearer_renewal_feed as coordinator
from gway_remote import bearer_renewal_status as diagnostics


class RenewalEvidenceTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        for key, value in (("STATE_DIR", self.root), ("INITIAL", self.root / "initial"),
                           ("OPERATOR_MODE", True)):
            ctx = patch.object(scheduler, key, value)
            ctx.start()
            self.addCleanup(ctx.stop)

    def save(self, name, data):
        path = self.root / name
        path.parent.mkdir(exist_ok=True, mode=0o700)
        path.write_text(json.dumps(data))
        path.chmod(0o600)
        return path

    def test_existing_uncertain_and_mismatched_completions_never_replay(self):
        entry = {"node": "gway-001", "days": 30, "lead_days": 3}
        runner = Mock()
        for record in ({"state": "uncertain", "stage": "dispatch_or_receipt"},
                       {"state": "complete", "result": "rotated", "identity": "observer"},
                       {"state": "complete", "result": "private"},
                       {"state": "complete"}):
            path = self.save("probe-gway-001.json", record)
            before = path.read_bytes()
            with self.assertRaises(coordinator.RenewalUncertain):
                coordinator.run(entry, self.root, probe=True, force=True,
                                runner=runner, bastion=lambda: True)
            self.assertEqual(path.read_bytes(), before)
        runner.assert_not_called()

    def test_status_for_all_is_read_only_and_redacted(self):
        self.save("state.json", {"phase": "sending", "pending": "private"})
        self.save("observer/probe-gway-001.json", {"state": "complete", "result": "not_due"})
        self.save("feed-gway-001.json", {"state": "complete", "result": "rotated",
                                         "identity": "feed:gway-001"})
        self.save("lcd-ocpp-abb-1/probe-gway-001.json", {"state": "uncertain", "reason": "private"})
        config = (True, [{"node": "gway-001"}], {}, {}, [{"origin": "ocpp-abb-1"}])
        output = io.StringIO()
        before = {p: p.read_bytes() for p in self.root.rglob("*") if p.is_file()}
        with patch.object(scheduler, "configure", return_value=config), \
                patch.object(diagnostics, "evidence", return_value={
                    "coordinator": "uncertain", "parent_valid": None}), \
                patch.object(scheduler, "issue") as issue, patch.object(scheduler, "send") as send, \
                patch.object(coordinator, "run") as run, contextlib.redirect_stdout(output):
            self.assertEqual(scheduler.cli(["status"]), 0)
        report = json.loads(output.getvalue())
        self.assertEqual(report["probe"]["action"], "review_issuance")
        self.assertEqual(report["execute"]["state"], "uncertain")
        self.assertEqual(report["observer"]["binding"], "legacy_path")
        self.assertEqual(report["feed:gway-001"]["binding"], "identity")
        self.assertEqual(report["lcd:ocpp-abb-1"]["state"], "uncertain")
        self.assertNotIn("private", output.getvalue())
        self.assertEqual(before, {p: p.read_bytes() for p in self.root.rglob("*") if p.is_file()})
        for mock in (issue, send, run):
            mock.assert_not_called()

    def test_operator_completion_requires_matching_principal_and_link(self):
        self.save("state.json", {"phase": "waiting", "pending": str(self.root / ("bearer-"+"a"*32)),
                                 "operator_principal": "a"*24})
        remote = {"found": True, "active": True, "scope": "gway:execute gway:read",
                  "linked": True, "unified_operator": True, "operator_principal": "a"*24}
        with patch.object(scheduler, "read_token", return_value=b"private"), \
                patch.object(scheduler, "remote_status", return_value=remote):
            self.assertEqual(diagnostics.status("execute", scheduler)["state"], "linked")
            remote["linked"] = False
            self.assertEqual(diagnostics.status("execute", scheduler)["state"], "waiting")
            remote["operator_principal"] = "b"*24
            self.assertEqual(diagnostics.status("execute", scheduler)["state"], "blocked")
            with patch.object(scheduler, "OPERATOR_MODE", False):
                self.assertEqual(diagnostics.status("execute", scheduler)["action"], "review_operator_policy")

    def test_only_read_only_preflight_retries_once(self):
        for outcomes, expected in (([255, 0], True), ([255, 255], False), ([1], False),
                                   ([subprocess.TimeoutExpired("ssh", 12), 0], True)):
            results = [Mock(returncode=i) if type(i) is int else i for i in outcomes]
            with patch.object(subprocess, "run", side_effect=results) as run, \
                    patch.object(scheduler.time, "sleep"):
                self.assertEqual(scheduler._reachable(), expected)
                self.assertEqual(run.call_count, len(results))
                for call in run.call_args_list:
                    self.assertEqual(call.args[0], scheduler.SSH + ["true"])
