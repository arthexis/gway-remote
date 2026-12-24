"""Doctor reports are projections, never execution or retry instructions."""
import argparse
import io
import json
import unittest
from contextlib import redirect_stdout
from unittest.mock import patch

from gway_remote import snapshot_doctor as doctor
from gway_remote.cli import operations


class SnapshotDoctorTests(unittest.TestCase):
    row = {"node": "gway-001", "identity_verified": True, "reachable": "reachable",
           "execute_available": True, "execution_health": "verified"}

    def test_options_do_not_mutate_or_forward(self):
        args = {"nodes": ["gway-001"], "doctor": True}
        self.assertEqual(doctor.options(args), (True, {"nodes": ["gway-001"]}))
        self.assertTrue(args["doctor"])
        for invalid in ("false", 0, None, []):
            with self.assertRaises(ValueError):
                doctor.options({"doctor": invalid})

    def test_mixed_fleet_and_unknown_capacity(self):
        report = doctor.diagnose({"nodes": [
            self.row, dict(self.row, node="gway-003", reachable="unknown",
                           registered=True, execute_available=False)]})
        self.assertEqual(report["attention"], 1)
        self.assertEqual(report["nodes"][1]["action"], "inspect_connectivity")
        self.assertEqual(report["nodes"][0]["finding"], "probe_verified")
        self.assertNotIn("capacity", str(report))

    def test_maintenance_and_scope_take_precedence_over_old_success(self):
        for field, value, finding in (("maintenance", "admission_closed", "admission_closed"),
                                      ("authorization", "read_only", "read_only")):
            ready = {field: value, "status": "recent_probe_passed"}
            report = doctor.diagnose(dict(self.row, readiness=ready))
            self.assertEqual(report["nodes"][0]["finding"], finding)

    def test_failed_probe_precedes_old_success(self):
        row = dict(self.row, execution_health="degraded", readiness={"status": "recent_probe_passed"})
        self.assertEqual(doctor.diagnose(row)["nodes"][0]["finding"], "probe_failed")

    def test_services_are_sanitized_and_limited(self):
        for services, finding in (([], "no_failed_services_observed"),
                                  (["a.service"], "failed_services"),
                                  (["../private"], "services_unknown"), (None, "services_unknown")):
            report = doctor.diagnose({"nodes": [{"node": "gway-005", "status": "ok",
                                      "sections": {"services": services, "logs": "private"}}]})
            self.assertEqual(report["nodes"][0]["finding"], finding)
            self.assertNotIn("private", str(report))

    def test_unknown_delivery_only_recommends_same_handle(self):
        for status in ("pending", "unavailable"):
            row = {"node": "gway-001", "status": status, "sections": {}, "request_id": "a" * 32}
            item = doctor.diagnose({"nodes": [row]})["nodes"][0]
            self.assertEqual(item["action"], "node_result")
            self.assertEqual(item["request_id"], row["request_id"])

    def test_limits_and_empty_input(self):
        for value in ([], {}, {"nodes": [self.row, self.row]}, {"nodes": [None]},
                      {"nodes": [dict(self.row, node="bad\nname")]}):
            with self.assertRaises(ValueError):
                doctor.diagnose(value)
        with self.assertRaises(ValueError):
            doctor.from_stream(io.BytesIO(b" " * (doctor.MAX_BYTES + 1)))
        self.assertEqual(doctor.diagnose({"nodes": [], "status": "busy"})["finding"], "busy")

    def test_cli_parity(self):
        parser = argparse.ArgumentParser()
        operations.register(parser.add_subparsers(dest="command"), (), ("doctor",))
        args = parser.parse_args(["doctor", "--from-stdin", "--json"])
        with patch("sys.stdin") as source, redirect_stdout(io.StringIO()) as output:
            source.buffer = io.BytesIO(json.dumps(self.row).encode())
            self.assertTrue(operations.dispatch(args, parser))
        self.assertEqual(json.loads(output.getvalue()), doctor.diagnose(self.row))
