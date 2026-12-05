import os
from pathlib import Path
import subprocess
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from gway_remote import mcp_read_ssh_mux as mux


class ReadSSHMuxTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        key, known = root / "key", root / "known"
        for p in (key, known):
            p.write_text("test")
            p.chmod(0o600)
        self.node = SimpleNamespace(node="gway-001", wireguard_address="10.0.0.1",
                                    remote_user="worker", ssh_host_alias="gway-001",
                                    host_key_sha256="a"*64, identity_file=key,
                                    known_hosts=known)
        self.argv = ["ssh", "-F", "/dev/null", "10.0.0.1", "gway-exec-protocol-v1"]
        self.calls = []
        self.env = patch.dict(os.environ, {"GWAY_MCP_READ_SSH_MUX_001":"1"})
        self.env.start()
        self.addCleanup(self.env.stop)

    def run_fake(self, argv, **kwargs):
        self.calls.append(argv)
        return SimpleNamespace(returncode=0)

    def call(self, operation="provider_read", node=None, runner=None):
        return mux.run_ssh(node or self.node, operation, self.argv,
                           runner or self.run_fake, input=b"test")

    def socket_arg(self, args):
        return next(x for x in args if x.startswith("ControlPath="))

    def test_one_request_reuses_private_socket_and_closes(self):
        with patch.object(mux.subprocess, "run", side_effect=self.run_fake):
            with mux.read_request_scope({"node":"gway-001"}):
                self.call("provider_select")
                first = self.socket_arg(self.calls[-1])
                self.assertIn("ControlPersist=15s", self.calls[-1])
                path = Path(first.split("=",1)[1])
                self.assertEqual(path.parent.stat().st_mode & 0o777, 0o700)
                path.touch()
                self.call()
                self.assertEqual(first, self.socket_arg(self.calls[-1]))
            self.assertIn("exit", self.calls[-1])
            self.assertFalse(path.parent.exists())
            with mux.read_request_scope({"node":"gway-001"}):
                self.call()
                self.assertNotEqual(first,self.socket_arg(self.calls[-1]))
        self.call()
        self.assertEqual(self.calls[-1],self.argv)

    def test_writes_other_nodes_and_disabled_flag_never_mux(self):
        with mux.read_request_scope({"node":"gway-001"}):
            for op in ("submit","provider_call","provider_owner_execute",
                       "provider_owner_read","deployment_run","cancel"):
                self.call(op)
                self.assertEqual(self.calls[-1],self.argv)
            other = SimpleNamespace(**vars(self.node))
            other.node = "gway-005"
            self.call(node=other)
            self.assertEqual(self.calls[-1],self.argv)
        for args in ({},{"node":"gway-005"}):
            with mux.read_request_scope(args):
                self.call()
                self.assertEqual(self.calls[-1],self.argv)
        with patch.dict(os.environ, {"GWAY_MCP_READ_SSH_MUX_001":"0"}):
            with mux.read_request_scope({"node":"gway-001"}):
                self.call()
                self.assertEqual(self.calls[-1],self.argv)

    def test_changed_identity_does_not_dispatch(self):
        with mux.read_request_scope({"node":"gway-001"}):
            self.call()
            self.node.identity_file.write_text("rotated credential")
            with self.assertRaises(ValueError):
                self.call()
        self.assertEqual(len(self.calls),1)

    def test_timeout_is_not_replayed(self):
        def failing(argv, **kwargs):
            self.calls.append(argv)
            raise subprocess.TimeoutExpired(argv[0],1)
        with mux.read_request_scope({"node":"gway-001"}):
            with self.assertRaises(subprocess.TimeoutExpired):
                self.call(runner=failing)
            self.assertEqual(len(self.calls),1)
            self.call()
            self.assertEqual(self.calls[-1],self.argv)

    def test_expired_scope_uses_new_non_mux_connection(self):
        with patch.object(mux.time,"monotonic",side_effect=[0,31]):
            with mux.read_request_scope({"node":"gway-001"}):
                self.call()
                self.assertEqual(self.calls[-1],self.argv)


if __name__ == "__main__":
    unittest.main()
