"""Opt-in warm SSH admission, lease and no-replay contract."""
import io
import json
import os
from pathlib import Path
import subprocess
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from gway_remote import mcp_warm_status_ssh as warm

REQUEST = {"node": "gway-001", "operation": "provider_read",
           "provider": "agentops", "tool": "status", "arguments": {}}
ARGV = ["ssh", "-F", "/dev/null", "-o", "StrictHostKeyChecking=yes",
        "-o", "ProxyCommand=none", "10.0.0.1", "gway-exec-protocol-v1"]


class WarmStatusTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        key, hosts = (Path(directory.name) / f for f in ("key", "hosts"))
        for p in (key, hosts):
            p.write_text("fixture")
            p.chmod(0o600)
        self.node = SimpleNamespace(node="gway-001", wireguard_address="10.0.0.1",
                                    remote_user="gway-relay", ssh_host_alias="gway-001",
                                    host_key_sha256="a"*64, identity_file=key,
                                    known_hosts=hosts, __post_init__=Mock())
        self.pool = warm._Pool()
        self.log = io.StringIO()
        self.patch("sys.stderr", self.log)
        self.client = Mock(return_value=SimpleNamespace(returncode=0, stdout=b"reply"))
        self.control = self.patch_object(warm.subprocess, "run",
                                         return_value=SimpleNamespace(returncode=0))
        self.patch_object(warm._Master, "present", return_value=True)
        self.addCleanup(lambda: self.pool._retire(self.pool.master))

    def patch(self, *args, **kwargs):
        return self._activate(patch(*args, **kwargs))

    def _activate(self, patcher):
        result = patcher.start()
        self.addCleanup(patcher.stop)
        return result

    def patch_object(self, *args, **kwargs):
        return self._activate(patch.object(*args, **kwargs))

    def run_status(self):
        return self.pool.run(self.node, ARGV, self.client, input=b"secret fixture",
                             capture_output=True, check=True, timeout=15)

    def events(self):
        return [json.loads(line.split(" ", 1)[1]) for line in self.log.getvalue().splitlines()]

    def test_flag_and_exact_read_are_required(self):
        with patch.dict(os.environ, {warm._FLAG: "0"}), warm.status_scope():
            self.assertFalse(warm.applies(self.node, REQUEST))
        with patch.dict(os.environ, {warm._FLAG: "1"}):
            self.assertFalse(warm.applies(self.node, REQUEST))
            with warm.status_scope():
                self.assertTrue(warm.applies(self.node, REQUEST))
                for overrides in ({"node": "gway-005"}, {"operation": "provider_call"},
                                  {"provider": "android"}, {"tool": "budget"},
                                  {"arguments": {"item": 1}}, {"operation": "provider_list"}):
                    self.assertFalse(warm.applies(self.node, {**REQUEST, **overrides}))
            self.assertFalse(warm.applies(self.node, REQUEST))

    def test_distinct_requests_share_one_idle_bounded_master(self):
        self.run_status()
        self.run_status()
        self.assertEqual(self.control.call_count, 2)
        start, check = (c.args[0] for c in self.control.call_args_list)
        self.assertIn("ControlPersist=30s", start)
        self.assertIn("-N", start)
        self.assertNotIn(ARGV[-1], start)
        self.assertIn("check", check)
        self.assertEqual(self.pool.master.directory.name, str(Path(self.pool.master.path).parent))
        self.assertEqual(os.stat(self.pool.master.directory.name).st_mode & 0o777, 0o700)
        for call in self.client.call_args_list:
            cmd = call.args[0]
            self.assertIn(self.pool.master.path, cmd)
            self.assertLess(cmd.index("ProxyCommand=/bin/false"), cmd.index("ProxyCommand=none"))
            self.assertIn("StrictHostKeyChecking=yes", cmd)
            self.assertEqual(cmd[-1], ARGV[-1])
        self.assertEqual([e["mode"] for e in self.events()], ["cold", "reused"])
        self.assertNotIn("secret fixture", self.log.getvalue())

    def test_expired_or_disconnected_master_is_replaced_before_dispatch(self):
        self.run_status()
        first = self.pool.master
        self.control.return_value = SimpleNamespace(returncode=1)
        # Simulate a failed health check, a failed stop, then healthy replacement.
        self.control.side_effect = [SimpleNamespace(returncode=i) for i in (1, 1, 0)]
        self.run_status()
        second = self.pool.master
        self.assertIsNot(first, second)
        self.assertFalse(Path(first.directory.name).exists())
        self.control.return_value = SimpleNamespace(returncode=0)
        self.control.side_effect = None
        second.created -= warm._MAX_AGE + 1
        self.run_status()
        self.assertIsNot(second, self.pool.master)
        self.assertEqual([e["mode"] for e in self.events()], ["cold", "recovered", "recovered"])

    def test_pin_mutation_cannot_reuse_existing_connection(self):
        self.run_status()
        self.node.known_hosts.write_text("changed")
        self.node.__post_init__.side_effect = ValueError("pin mismatch")
        with self.assertRaisesRegex(ValueError, "pin mismatch"):
            self.run_status()
        self.assertIsNone(self.pool.master)
        self.assertEqual(self.client.call_count, 1)

    def test_missing_setup_uses_original_route_once_without_a_control_socket(self):
        self.control.return_value = SimpleNamespace(returncode=255)
        self.run_status()
        self.assertIsNone(self.pool.master)
        self.client.assert_called_once()
        self.assertEqual(self.client.call_args.args[0], ARGV)
        self.assertEqual(self.events()[0]["mode"], "fresh_setup_unavailable")

    def test_channel_failure_is_not_replayed_but_next_call_recovers(self):
        self.client.side_effect = subprocess.CalledProcessError(255, "ssh")
        with self.assertRaises(subprocess.CalledProcessError):
            self.run_status()
        self.client.assert_called_once()
        self.assertIsNone(self.pool.master)
        self.client.side_effect = None
        self.run_status()
        self.assertEqual([e["outcome"] for e in self.events()], ["error", "ok"])

    def test_excess_parallelism_does_not_join_master(self):
        for _ in range(4):
            self.assertTrue(self.pool.slots.acquire(blocking=False))
        self.run_status()
        self.assertFalse(self.control.called)
        self.assertEqual(self.client.call_args.args[0], ARGV)
        self.assertEqual(self.events()[0]["mode"], "fresh_busy")
