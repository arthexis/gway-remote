from tempfile import TemporaryDirectory
from unittest.mock import patch
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path
import unittest

spec = spec_from_file_location("backend_pair", Path(__file__).resolve().parents[2] /
                              "scripts/deploy-backend-pair.py")
pair = module_from_spec(spec)
spec.loader.exec_module(pair)


class BackendPairTests(unittest.TestCase):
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
