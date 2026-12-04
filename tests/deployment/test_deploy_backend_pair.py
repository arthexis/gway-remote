from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path
from threading import Barrier, Lock
import unittest

spec = spec_from_file_location("backend_pair", Path(__file__).resolve().parents[2] /
                              "scripts/deploy-backend-pair.py")
pair = module_from_spec(spec)
spec.loader.exec_module(pair)


class BackendPairTests(unittest.TestCase):
    def test_parallel_starts_both_then_verifies(self):
        together = Barrier(2)
        finished = set()
        guard = Lock()

        def run(phase):
            if phase == "verify":
                self.assertEqual(finished, {"local", "watchtower"})
            else:
                together.wait(timeout=4)
                with guard:
                    finished.add(phase)
            return 0

        self.assertEqual(pair.install_pair(run, True, True),
                         {"local": 0, "watchtower": 0, "verify": 0})

    def test_sequential_fallback_and_separate_results(self):
        for local, remote in ((0, 0), (2, 0), (0, 3), (2, 3)):
            with self.subTest(local=local, remote=remote):
                calls = []
                codes = {"local": local, "watchtower": remote, "verify": 0}

                def run(phase):
                    calls.append(phase)
                    return codes[phase]

                expected = ["local", "watchtower"] + ([] if local or remote else ["verify"])
                self.assertEqual(pair.install_pair(run, True, False),
                                 {k: codes[k] for k in expected})
                self.assertEqual(calls, expected)

    def test_node_only_never_probes_or_installs_watchtower(self):
        def run(phase):
            self.assertEqual(phase, "local")
            return 0

        self.assertEqual(pair.install_pair(run, False, True), {"local": 0})

    def test_unknown_or_runtime_diff_keeps_sequence(self):
        self.assertTrue(pair.orchestration_only(pair.SAFE))
        self.assertFalse(pair.orchestration_only(["scripts/deploy-backend-local.sh"]))
        for extra in ("gway_remote/mcp_bridge_transport.py", "ansible/playbooks/watchtower-mcp.yml",
                      "scripts/watchtower-auto-deploy.sh", "unknown.md"):
            self.assertFalse(pair.orchestration_only([pair.WORKFLOW, extra]))
