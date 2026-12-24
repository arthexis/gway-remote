from tempfile import TemporaryDirectory
from unittest.mock import patch
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path
import unittest
import os
import sys
import subprocess

spec = spec_from_file_location("backend_pair", Path(__file__).resolve().parents[2] /
                              "scripts/deploy-backend-pair.py")
pair = module_from_spec(spec)
spec.loader.exec_module(pair)


class BackendPairTests(unittest.TestCase):
    def test_planner_output_and_multifile_diff(self):
        before, head = "a" * 40, "b" * 40
        for paths, watch, remote, local, expected in (
            ([pair.WORKFLOW, pair.COORDINATOR], "true", "true", 0, True),
            ([pair.WORKFLOW, "gway_remote/mcp_http.py"], "true", "true", 0, False),
            ([pair.WORKFLOW, pair.COORDINATOR], "true", "false", 0, False),
            ([pair.WORKFLOW, pair.COORDINATOR], "true", "true", 1, False),
            ([pair.WORKFLOW, pair.COORDINATOR], "false", "", 0, False),
        ):
            with self.subTest(paths=paths, watch=watch, remote=remote, local=local), TemporaryDirectory() as tmp:
                output = Path(tmp) / "output"
                env = dict(PUSH_BEFORE=before, GITHUB_SHA=head, WATCHTOWER_DEPLOY=watch,
                           WATCHTOWER_BASELINE=remote, GITHUB_OUTPUT=str(output))
                diff = b"\x00".join(p.encode() for p in paths) + b"\x00"
                with patch.dict(os.environ, env), patch.object(sys, "argv", ["planner", "--plan"]), \
                     patch.object(pair, "first_activation", return_value=False), \
                     patch.object(pair.subprocess, "check_output", side_effect=[head + "\n", diff]), \
                     patch.object(pair.subprocess, "run", side_effect=[
                         subprocess.CompletedProcess([], 0), subprocess.CompletedProcess([], local)]) as run:
                    self.assertEqual(pair.main(), 0)
                baseline = ("true" if local == 0 else "false") if watch == "true" and pair.orchestration_only(paths) else "not-checked"
                self.assertEqual(output.read_bytes(), f"local_baseline={baseline}\nparallel={str(expected).lower()}\n".encode())
                if watch == "false":
                    self.assertEqual(run.call_count, 1)

    def test_manual_grouped_release_never_infers_parallel_from_push(self):
        head = "a" * 40
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "output"
            with patch.dict(os.environ, {"GITHUB_SHA": head, "WATCHTOWER_DEPLOY": "true",
                                           "GITHUB_OUTPUT": str(path)}, clear=True), \
                    patch.object(pair, "first_activation", return_value=False), \
                    patch.object(pair.subprocess, "check_output", return_value=head+"\n") as probe:
                self.assertEqual(pair.manual_plan(), 0)
                self.assertEqual(probe.call_count, 1)
            self.assertIn("parallel=false", path.read_text())

    def test_unknown_or_runtime_diff_keeps_sequence(self):
        self.assertTrue(pair.orchestration_only(pair.SAFE))
        self.assertTrue(pair.orchestration_only([pair.COORDINATOR]))
        self.assertFalse(pair.orchestration_only([pair.COORDINATOR, "gway_remote/mcp_bridge_transport.py"]))
        self.assertFalse(pair.orchestration_only(["scripts/deploy-backend-local.sh"]))
        for extra in ("gway_remote/mcp_bridge_transport.py", "ansible/playbooks/watchtower-mcp.yml",
                      "scripts/watchtower-auto-deploy.sh", "unknown.md"):
            self.assertFalse(pair.orchestration_only([pair.WORKFLOW, extra]))

    def test_legacy_broker_requires_explicit_maintenance(self):
        # The ordinary coordinator does not acquire cross-host gates.
        with patch.object(pair, "gate_version", side_effect=(3, 2)):
            self.assertTrue(pair.first_activation())
        with patch.object(pair, "gate_version", side_effect=(3, 3)):
            self.assertFalse(pair.first_activation())

    def test_literal_gate_capability(self):
        with TemporaryDirectory() as tmp:
            gate = Path(tmp)/"gate.py"
            self.assertEqual(pair.gate_version(gate), 0)
            gate.write_text("fixture = True\n")
            self.assertEqual(pair.gate_version(gate), 1)
            gate.write_text("GATE_CAPABILITY_VERSION = 3\n")
            self.assertEqual(pair.gate_version(gate), 3)
            gate.write_text("GATE_CAPABILITY_VERSION = 3\nGATE_CAPABILITY_VERSION = 2\n")
            with self.assertRaises(ValueError):
                pair.gate_version(gate)
