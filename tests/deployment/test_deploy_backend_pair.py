from contextlib import redirect_stdout
from io import StringIO
from tempfile import TemporaryDirectory
from unittest.mock import patch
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

    def test_parallel_children_do_not_share_io_flags(self):
        with TemporaryDirectory() as temp:
            root = Path(temp)
            driver = root / "phase.py"
            driver.write_text("""import os
from pathlib import Path
import sys
import time

phase = sys.argv[1]
ready = Path(sys.argv[2])
if phase == "watchtower":
    for fd in (1, 2):
        os.set_blocking(fd, False)
    ready.touch()
elif phase == "local":
    deadline = time.monotonic() + 5
    while not ready.exists() and time.monotonic() < deadline:
        time.sleep(.01)
    assert ready.exists(), "the two children did not overlap"
    assert all(os.get_blocking(fd) for fd in (0, 1, 2)), "nonblocking fd leaked"
    assert os.read(0, 1) == b"", "installer unexpectedly shares stdin"
print("fixture-" + phase)
print("fixture-stderr-" + phase, file=sys.stderr)
""")
            for phase in ("local", "watchtower", "verify"):
                script = root / f"deploy-backend-{phase}.sh"
                script.write_text(f'python3 "{driver}" {phase} "{root / "ready"}"\n')
            log = StringIO()
            with patch.object(pair, "HERE", root), redirect_stdout(log):
                self.assertEqual(pair.install_pair(pair.run_phase, True, True),
                                 {"local": 0, "watchtower": 0, "verify": 0})
            for phase in ("local", "watchtower", "verify"):
                self.assertIn(f"fixture-{phase}", log.getvalue())
                self.assertIn(f"fixture-stderr-{phase}", log.getvalue())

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
        self.assertTrue(pair.orchestration_only([pair.COORDINATOR]))
        self.assertFalse(pair.orchestration_only([pair.COORDINATOR, "gway_remote/mcp_bridge_transport.py"]))
        self.assertFalse(pair.orchestration_only(["scripts/deploy-backend-local.sh"]))
        for extra in ("gway_remote/mcp_bridge_transport.py", "ansible/playbooks/watchtower-mcp.yml",
                      "scripts/watchtower-auto-deploy.sh", "unknown.md"):
            self.assertFalse(pair.orchestration_only([pair.WORKFLOW, extra]))

    def test_first_activation_orders_freeze_local_verify_thaw(self):
        calls = []
        revision = "a"*40
        def gateway(op, token, rev="-"):
            calls.append((op, rev))
            self.assertEqual(len(token), 32)
            return {"revision": revision}
        def run(phase):
            calls.append(phase)
            return 0
        self.assertEqual(pair.guarded_first_activation(run, True, gateway=gateway,
                                                       active_version=lambda: 3),
                         {"local": 0, "watchtower": 0, "verify": 0})
        self.assertEqual(calls, [("freeze", "-"), ("status", revision), "local",
                                 ("status", revision), ("thaw", revision),
                                 "watchtower", "verify"])

    def test_first_activation_never_thaws_or_continues_on_failure(self):
        for failure in ("freeze", "status", "local", "version", "thaw"):
            with self.subTest(failure=failure):
                calls = []
                def gateway(op, token, rev="-"):
                    calls.append(op)
                    if op == failure:
                        raise RuntimeError("fixture")
                    return {"revision": "a"*40}
                def run(phase):
                    calls.append(phase)
                    return 3 if phase == failure else 0
                with redirect_stdout(StringIO()):
                    result = pair.guarded_first_activation(
                        run, True, gateway=gateway,
                        active_version=lambda: 2 if failure == "version" else 3)
                self.assertTrue(any(result.values()))
                self.assertNotIn("watchtower", calls)
                self.assertNotIn("verify", calls)
                if failure != "thaw":
                    self.assertNotIn("thaw", calls)
                if failure in ("freeze", "status"):
                    self.assertNotIn("local", calls)

    def test_gateway_gate_rejects_unowned_or_incomplete_response(self):
        import subprocess
        import json
        token, rev = "b"*32, "a"*40
        for response in ({"revision": rev, "profile_rollback_ready": False},
                         {"revision": "c"*40, "profile_rollback_ready": True}):
            with patch.object(pair.subprocess, "run", return_value=
                              subprocess.CompletedProcess([], 0, json.dumps(response), "")):
                with self.assertRaises(RuntimeError):
                    pair.gateway_gate("status", token, rev)
        with patch.object(pair.subprocess, "run") as invoke:
            with self.assertRaises(ValueError):
                pair.gateway_gate("freeze", "invalid")
            invoke.assert_not_called()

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
