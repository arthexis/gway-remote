"""Real local contention and synthetic canary admission; no real nodes."""
import fcntl
import os
from pathlib import Path
import subprocess
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from gway_remote import canary_deploy as gate

ROOT = Path(__file__).resolve().parents[2]


class QueueTests(unittest.TestCase):
    def test_https_reads_do_not_wait_for_publication(self):
        import textwrap
        raw = (ROOT / ".github/workflows/agentops-status-https-cutover.yml").read_text()
        group = raw.split("concurrency:\n  group: ", 1)[1].splitlines()[0]
        self.assertIn("inputs.phase != 'verify-enable'", group)
        for prefix in ("verify-", "preflight-", "inspect-"):
            self.assertIn(f"startsWith(inputs.phase, '{prefix}')", group)
        snippet = raw.split('          case "$PHASE" in', 1)[1].split(
            "          python3 -IB gway_remote/canary_deploy.py", 1)[0]
        with tempfile.TemporaryDirectory() as tmp:
            scripts = Path(tmp) / "scripts"
            scripts.mkdir()
            (scripts / "operator-deploy-lock.sh").write_text(
                "operator_deploy_lock_acquire() { echo writer; }\n")
            for phase in raw.split("options: [", 1)[1].split("]", 1)[0].split(", "):
                read = phase == "trace-task-status" or phase.startswith(("verify-", "preflight-", "inspect-")) and phase != "verify-enable"
                actual = subprocess.check_output(
                    ["bash", "-eu", "-c", 'case "$PHASE" in' + textwrap.dedent(snippet)],
                    cwd=tmp, env={**os.environ, "PHASE": phase}, text=True)
                self.assertEqual(actual.strip(), "" if read else "writer", phase)

    def test_mutating_workflows(self):
        for name in ("deploy-backend", "agentops-status-https-cutover"):
            with self.subTest(name=name):
                raw = (ROOT / f".github/workflows/{name}.yml").read_text()
                policy = raw.split("\nconcurrency:\n", 1)[1].split("\n\n", 1)[0]
                self.assertIn("  queue: max", policy)
                self.assertIn("  cancel-in-progress: false", policy)
                self.assertIn("remote-backend-pair" if name == "deploy-backend" else "watchtower-gateway-service", policy)
                if name not in ("remote", "appliance-deploy", "deploy-backend"):
                    self.assertLess(raw.index("operator_deploy_lock_acquire"),
                                    raw.index("gway_remote/canary_deploy.py"))

    def test_gateway_publication_scopes(self):
        workflows = {p.stem: p.read_text() for p in (ROOT / ".github/workflows").glob("*.yml")}
        def participants(group):
            return {name for name, raw in workflows.items() if group in raw}

        self.assertFalse(participants("gway-001-deployment"))
        self.assertEqual(participants("watchtower-odoo-reader"),
                         {"watchtower-odoo-stage", "watchtower-odoo-local-optin"})
        service = "watchtower-gateway-service"
        self.assertEqual(participants(service), {
            "deploy-backend", "watchtower-odoo-local-optin",
            "watchtower-routing-window", "agentops-status-https-cutover"})
        backend = workflows["deploy-backend"]
        self.assertEqual(backend.count(service), 2)
        for mode in ("parallel", "sequential"):
            self.assertIn(f"  deploy-watchtower-{mode}:\n    concurrency:\n      group: {service}\n"
                          "      cancel-in-progress: false\n      queue: max", backend)
        https = workflows["agentops-status-https-cutover"]
        self.assertIn("""contains(fromJSON('["verify-enable","start-worker","stop-worker","restart-v2","restart-v3"]'), inputs.phase) && format('worker-{0}', github.run_id)""", https)
        self.assertIn("inputs.phase == 'trace-task-status'", https)
        self.assertIn("format('profile-{0}', github.run_id)", workflows["satellite-runtime-profile"])

    def test_independent_application_publications(self):
        for name in ("aeon-score-deploy", "webos-tv-deploy", "ocpp-simulator-deploy",
                     "gway-box-timer-deploy"):
            with self.subTest(name=name):
                raw = (ROOT / f".github/workflows/{name}.yml").read_text()
                self.assertIn("group: " + name + "\n", raw)
                self.assertNotIn("operator-deploy-lock", raw)
                self.assertNotIn("gway-001-deployment", raw)
                self.assertIn("gway_remote/canary_deploy.py", raw)
                self.assertIn("queue: max", raw)

    def test_receiver_and_workload_queues_follow_the_mutated_resource(self):
        remote = (ROOT / ".github/workflows/remote.yml").read_text()
        self.assertNotIn("gway-001-deployment", remote)
        for name in ("appliance-gway-lcd-sound", "appliance-ocpp-csms", "remote-system-health"):
            self.assertIn(name, remote)
        satellite = (ROOT / ".github/workflows/satellite-runtime-profile.yml").read_text()
        self.assertIn("inputs.phase == 'node-apply' && format('receiver-{0}', inputs.node)", satellite)
        self.assertIn("inputs.phase == 'node-plan' && format('observation-{0}', github.run_id)", satellite)
        routing = (ROOT / ".github/workflows/watchtower-routing-window.yml").read_text()
        group = routing.split("concurrency:\n  group: ", 1)[1].splitlines()[0]
        for operation in ("status_concurrency","ssh_compare","https_compare","outbound_https_canary"):
            self.assertIn(f"inputs.operation == '{operation}'", group)
        for operation in ("routing_window","ssh_reuse_trial","ssh_warm_status_trial","ssh_warm_navigation_trial"):
            self.assertNotIn(operation, group)
        self.assertIn("format('observation-{0}', github.run_id)", group)

    def test_admission_under_lock_after_wait(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(gate, "local", return_value=True), \
                patch.dict(os.environ, HOME=folder, GITHUB_ACTIONS="true", GITHUB_SHA="a"*40), \
                patch.object(gate.pwd, "getpwuid") as user, patch.object(gate, "health") as health:
            user.return_value.pw_dir = folder
            path = Path(folder) / ".local/state/gway-remote/deploy.lock"

            def lookup(command, **kwargs):
                with path.open() as probe, self.assertRaises(BlockingIOError):
                    fcntl.flock(probe, fcntl.LOCK_EX | fcntl.LOCK_NB)
                return ("a" if command[0] == "git" else "b") * 40

            with patch.object(subprocess, "check_output", side_effect=lookup), \
                    self.assertRaisesRegex(RuntimeError, "superseded"), gate.transaction():
                self.fail("stale checkout admitted")
            health.assert_not_called()
            health.side_effect = RuntimeError("unsafe sample")
            with patch.object(subprocess, "check_output", return_value="a"*40), \
                    self.assertRaisesRegex(RuntimeError, "unsafe sample"), gate.transaction():
                self.fail("unsafe node admitted")
            with gate.locked(path):
                pass

    def test_wait_then_exclusive_and_release_after_failure(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder).resolve() / "deploy.lock"
            path.touch(mode=0o600)
            with path.open() as holder:
                fcntl.flock(holder, fcntl.LOCK_EX)
                release = threading.Timer(.15, fcntl.flock, args=(holder, fcntl.LOCK_UN))
                start = time.monotonic()
                release.start()
                with self.assertRaisesRegex(RuntimeError, "rollback"):
                    with gate.locked(path):
                        self.assertGreaterEqual(time.monotonic()-start, .1)
                        with self.assertRaises(BlockingIOError):
                            fcntl.flock(holder, fcntl.LOCK_EX | fcntl.LOCK_NB)
                        raise RuntimeError("rollback")
                release.join()
                fcntl.flock(holder, fcntl.LOCK_EX | fcntl.LOCK_NB)

    def test_timeout_and_unsafe_lock(self):
        self.assertEqual(gate.WAIT_SECONDS, 900)
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder).resolve() / "deploy.lock"
            with gate.locked(path), patch.object(gate, "WAIT_SECONDS", .05):
                with self.assertRaises(RuntimeError), gate.locked(path):
                    self.fail("entered while busy")
            path.chmod(0o666)
            with self.assertRaises(PermissionError), gate.locked(path):
                self.fail("insecure lock")

    def test_superseded_or_unavailable_revision(self):
        with patch.dict(os.environ, GITHUB_SHA="a"*40), patch.object(
                subprocess, "check_output", side_effect=["a"*40, "b"*40]):
            with self.assertRaisesRegex(RuntimeError, "superseded"):
                gate.revision()
        with patch.object(subprocess, "check_output", side_effect=subprocess.TimeoutExpired("gh", 20)):
            with self.assertRaises(subprocess.TimeoutExpired):
                gate.revision()

    def test_monitor(self):
        sample = dict(epoch=1000, samples=150, missing=0, uv=0, flags=65536,
                      watchdog_s=9, available_kib=600000, temp_mc=65000, gap_ms=2010,
                      io_busy_permille=90)
        gate.check_sample(sample, 1000)
        for key, value in dict(epoch=900, samples=1, missing=1, uv=1, flags=4,
                               watchdog_s=4, available_kib=4096, temp_mc=80000,
                               gap_ms=10000, io_busy_permille=None).items():
            with self.subTest(key=key), self.assertRaises(RuntimeError):
                gate.check_sample({**sample, key:value}, 1000)

    def test_other_nodes_unchanged(self):
        with patch.object(gate, "local", return_value=False), patch.dict(os.environ, RUNNER_NAME="other"), \
                patch.object(gate, "health", side_effect=AssertionError):
            with gate.transaction():
                pass
