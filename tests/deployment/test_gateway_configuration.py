"""Real process contention on an isolated gateway operator descriptor."""
import fcntl
import os
from pathlib import Path
import runpy
import subprocess
import sys
import tempfile
import unittest

SCRIPTS = Path(__file__).resolve().parents[2] / "scripts"
GUARD = SCRIPTS / "gateway_config_transaction.py"


class GatewayConfigurationTests(unittest.TestCase):
    def test_backend_contention_and_cleanup(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "deploy.lock"
            path.touch(mode=0o600)
            acquire = runpy.run_path(str(GUARD))["_gateway_transaction"]
            child = [sys.executable, "-I", "-c", GUARD.read_text() + """
import sys
print("ready", flush=True)
fd = _gateway_transaction(Path(sys.argv[1]), os.getuid(), wait=True)
print("entered", flush=True)
""", str(path)]
            with path.open() as backend:
                fcntl.flock(backend, fcntl.LOCK_EX)
                with self.assertRaises(BlockingIOError):
                    acquire(path, os.getuid())
                with subprocess.Popen(child, stdout=subprocess.PIPE, text=True) as timer:
                    self.assertEqual(timer.stdout.readline(), "ready\n")
                    self.assertIsNone(timer.poll())
                    fcntl.flock(backend, fcntl.LOCK_UN)
                    self.assertEqual(timer.communicate(timeout=5)[0], "entered\n")
                    self.assertEqual(timer.returncode, 0)
                fd = acquire(path, os.getuid())
                try:
                    with self.assertRaises(BlockingIOError):
                        fcntl.flock(backend, fcntl.LOCK_EX | fcntl.LOCK_NB)
                finally:
                    os.close(fd)
            path.chmod(0o666)
            with self.assertRaises(PermissionError):
                acquire(path, os.getuid())
            link = path.with_name("alias")
            link.symlink_to(path)
            with self.assertRaises(PermissionError):
                acquire(link, os.getuid())

    def test_routing_payload_and_invocation(self):
        workflow = (SCRIPTS.parent / ".github/workflows/watchtower-routing-window.yml").read_text()
        bundle = workflow.split("receipt=$(", 1)[1].split(" | ssh -T", 1)[0]
        payload = subprocess.check_output(["bash", "-ec", bundle], cwd=SCRIPTS.parent, text=True)
        subprocess.run(["sh", "-n"], input=payload, text=True, check=True)
        self.assertIn(GUARD.read_text(), payload)
        self.assertIn("fd = gateway_transaction(cleanup=True)", payload)
        self.assertLess(payload.index("operator_deploy_lock_acquire existing"), payload.index('tee "$dropin"'))
        self.assertIn('[ "$invocation" = "$4" ] || exit 3', payload)
        self.assertIn("steps.window.outputs.invocation", workflow)

    def test_ssh_publishers_guard_writes_only(self):
        for name, write, read in (
            ("agentops-status-https-cutover", ["watchtower-stage-v2", "a" * 40],
             ["watchtower-verify-v2", "a" * 40]),
            ("watchtower-odoo-local-optin", ["watchtower-prepare"], ["watchtower-verify"]),
        ):
            source = SCRIPTS / (name + ".py")
            payload = runpy.run_path(str(source))["gateway_payload"]()
            # Stop before any host operation, including identity checks.
            ns = {"__name__": "fixture"}
            exec(compile(payload, name, "exec"), ns)
            self.assertIn("gateway_transaction", ns)
            from unittest.mock import Mock, patch
            for args, expected in ((write, True), (read, False)):
                guard = Mock(side_effect=InterruptedError)
                with patch.object(sys, "argv", ["-", *args]), patch.dict(ns, {
                        "gateway_transaction": guard, "watchtower_verify": Mock(),
                        "verify_runtime": Mock(side_effect=ValueError), "verify_v2": Mock(),
                        "watchtower_prepare": Mock(), "stage_v2": Mock()}):
                    try:
                        ns["main"]()
                    except (ValueError, RuntimeError, InterruptedError):
                        pass
                    self.assertEqual(guard.called, expected)
