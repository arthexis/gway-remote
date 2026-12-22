"""Hermetic batch inspection contract and filtering."""
from contextlib import nullcontext
import json
import shlex
import sqlite3
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

from gway_remote.mcp_node_inspect import SECTIONS, _BATCH, _command, inspect_nodes


class InspectionTests(unittest.TestCase):
    def inspect(self, args, execute, ledger=None):
        return inspect_nodes(args, execute=execute, ledger=ledger, principal="owner")

    def test_program_is_fixed_and_under_command_limit(self):
        command = _command(SECTIONS)
        argv = shlex.split(command)
        self.assertLessEqual(len(command.encode()), 4096)
        self.assertEqual(argv[:4], ["/usr/bin/python3", "-I", "-S", "-c"])
        compile(argv[-1], "<probe>", "exec")
        self.assertNotIn("sudo", command)
        self.assertIn("--output-fields=PRIORITY", command)

    def test_entire_batch_validated_before_first_call(self):
        run = Mock()
        nodes = ["gway-001"]
        for args in ({"nodes": []}, {"nodes": nodes*2}, {"nodes": nodes + ["bogus;id"]},
                     {"nodes": nodes, "sections": ["memory", "memory"]},
                     {"nodes": nodes, "sections": ["disk;id"]}, {"nodes": nodes, "command": "id"},
                     {"nodes": ["gway-001", "gway-002", "gway-003", "gway-004"]}):
            with self.assertRaises(ValueError):
                self.inspect(args, run)
        with _BATCH:
            self.assertEqual(self.inspect({"nodes": nodes}, run)["status"], "busy")
        run.assert_not_called()

    def test_order_isolation_and_no_raw_payloads(self):
        def execute(a):
            if a["node"] == "gway-002":
                raise PermissionError("private details")
            if a["node"] == "gway-003":
                return dict(a, status="uncertain")
            return dict(a, status="succeeded", truncated=False, stderr="private",
                        stdout=json.dumps({"logs": {"visible_errors": 2},
                                           "network": {"eth0": "private"},
                                           "services": ["../../private"], "extra": "private"}))

        nodes = ["gway-001", "gway-002", "gway-003"]
        rows = self.inspect({"nodes": nodes, "sections": ["logs", "network", "services"]}, execute)["nodes"]
        self.assertEqual([r["node"] for r in rows], nodes)
        self.assertEqual(len({r["request_id"] for r in rows}), 3)
        self.assertEqual([r["status"] for r in rows], ["partial", "unavailable", "pending"])
        self.assertEqual(rows[0]["sections"]["logs"]["visible_errors"], 2)
        self.assertEqual(rows[-1]["recommended_action"], "node_result")
        self.assertNotIn("private", json.dumps(rows))

    def test_deployment_only_is_local_and_owner_scoped(self):
        db = sqlite3.connect(":memory:", check_same_thread=False)
        self.addCleanup(db.close)
        db.execute("CREATE TABLE requests(principal,node,command,state,updated_at)")
        db.executemany("INSERT INTO requests VALUES(?,?,?,?,?)", [
            ("owner", "gway-001", "deployment:private", "succeeded", "2026-01-01T12:00:00Z"),
            ("other", "gway-001", "deployment:other", "failed", "2026-01-01T13:00:00Z")])
        run = Mock()
        ledger = SimpleNamespace(read_connection=lambda: nullcontext(db))
        row = self.inspect({"nodes": ["gway-001"], "sections": ["deployment"]}, run, ledger)["nodes"][0]
        self.assertEqual(row["sections"]["deployment"]["state"], "succeeded")
        self.assertNotIn("private", json.dumps(row))
        run.assert_not_called()

    def test_mismatched_or_truncated_receipt_is_never_projected(self):
        for overrides in ({"request_id": "0"}, {"node": "gway-002"}, {"truncated": True}):
            def execute(a):
                return {**a, "status": "succeeded", "truncated": False,
                        "stdout": '{"logs":{"visible_errors":1}}', **overrides}
            row = self.inspect({"nodes": ["gway-001"], "sections": ["logs"]}, execute)["nodes"][0]
            self.assertEqual(row["status"], "unavailable")
