"""Synthetic transfer through signed session, pinned transport and node parser."""
import base64
import hashlib
import os
from pathlib import Path
import secrets
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from gway_remote import node_file_upload as upload, node_upload_storage as storage
from gway_remote.mcp_bearer import BearerRegistry, BearerVerifier
from gway_remote.mcp_bridge_gateway_dispatch import dispatch_node_tool
from gway_remote.mcp_bridge_sessions import BridgeSessions
from gway_remote.mcp_bridge_transport import AuthenticatedBridge, canonical, sign
from gway_remote.node_exec_protocol import serve_one
from gway_remote.watchtower_exec_auth import AuthorizedExecution
from gway_remote.watchtower_exec_transport import SSHTransport


class UploadTests(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(storage, "_home", return_value=self.home))
        self.enterContext(patch("gway_remote.node_exec_protocol.require_account"))
        self.node = "gway-099"
        pin = SimpleNamespace(node=self.node, wireguard_address="10.0.0.99",
                              known_hosts="fixture", identity_file="fixture",
                              ssh_host_alias="fixture", remote_user="fixture")
        self.calls = 0

        def run(argv, **options):
            self.calls += 1
            self.assertEqual(argv[-1], "gway-exec-protocol-v1")
            result = serve_one(options["input"], hostname=self.node, trusted_relay=True)
            return SimpleNamespace(stdout=canonical(result))

        relay = SimpleNamespace(enabled=True, transport=SSHTransport(pin, run=run))
        self.execution = AuthorizedExecution(None, None, relay, enabled=True)
        self.row = dict(node=self.node, registered=True, identity_verified=True,
                        execute_eligible=True, reachable="reachable", address=pin.wireguard_address)
        self.enterContext(patch("gway_remote.watchtower_exec_auth.node_registry_inventory.load",
                                return_value={"nodes": [self.row]}))
        db = self.home / "auth" / "test.sqlite3"
        registry = BearerRegistry(db)
        self.token = registry.issue(scope="gway:execute", operator_approved=True)
        self.read = registry.issue()
        self.verifier = BearerVerifier(db)
        self.principal = self.verifier.execution_principal(self.token)
        self.sessions = BridgeSessions(verifier=self.verifier, execution=self.execution,
                                       allowed_node=lambda token, node: node == self.node,
                                       read_principal=lambda token: "reader")
        self.sid = self.sessions.register(token=self.token, audience=self.node)
        self.key = secrets.token_bytes(32)
        self.bridge = AuthenticatedBridge(self.key, audience=self.node, dispatch=None, sessions=self.sessions)
        self.enterContext(patch("gway_remote.mcp_bridge_gateway_dispatch.call_unix", new=self.send))
        self.args = dict(node=self.node, request_id="a"*32, destination="staging",
                         size=3, sha256=hashlib.sha256(b"abc").hexdigest())

    def send(self, path, key, envelope, *, session_id, require_signed_reply, **kwargs):
        self.assertTrue(require_signed_reply)
        signed = dict(envelope=envelope, session_id=session_id)
        return self.bridge.process(canonical(dict(signed, signature=sign(key, signed))))

    def call(self, action, **fields):
        return dispatch_node_tool(socket_path=None, key=self.key, session_id=self.sid,
                                  audience=self.node, principal=self.principal, name="node_file_upload",
                                  arguments={**self.args, "action": action, **fields})

    def append(self, offset, data):
        return self.call("append", offset=offset, data=base64.b64encode(data).decode())

    def test_release_size(self):
        size = 48_675_161
        block = bytes(range(256)) * (upload.CHUNK // 256)
        digest = hashlib.sha256()
        for start in range(0, size, upload.CHUNK):
            digest.update(block[:size-start])
        self.args.update(size=size, sha256=digest.hexdigest())
        self.assertEqual(self.call("begin")["offset"], 0)
        backup = self.home / "unrelated"
        stop = threading.Event()

        def fake_backup():
            with backup.open("wb") as out:
                while not stop.wait(.01):
                    out.write(b"x")
                    out.flush()

        worker = threading.Thread(target=fake_backup)
        worker.start()
        try:
            for start in range(0, size, upload.CHUNK):
                piece = block[:size-start]
                self.assertEqual(self.append(start, piece)["offset"], start + len(piece))
                if start == upload.CHUNK:
                    self.sessions.revoke(self.sid)
                    self.sid = self.sessions.register(token=self.token, audience=self.node)
                    self.assertEqual(self.call("status")["offset"], start + len(piece))
                    with patch.object(os, "pwrite", side_effect=AssertionError("duplicate write")):
                        self.assertEqual(self.append(start, piece)["offset"], start + len(piece))
        finally:
            stop.set()
            worker.join()
        self.assertGreater(backup.stat().st_size, 0)
        receipt = self.call("complete")
        self.assertEqual(receipt, self.call("complete"))
        path = self.home / receipt["path"]
        self.assertEqual(path.stat().st_size, size)
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        actual = hashlib.sha256()
        with path.open("rb") as stream:
            while data := stream.read(65536):
                actual.update(data)
        self.assertEqual(actual.digest(), digest.digest())
        self.assertEqual(list(path.parent.iterdir()), [path])

    def test_incomplete_digest_conflict_and_cancellation(self):
        self.assertEqual(self.call("begin"), self.call("begin"))
        self.assertEqual(self.call("complete")["status"], "incomplete")
        self.assertEqual(self.call("begin", size=4)["status"], "conflict")
        self.append(0, b"bad")
        self.assertEqual(self.append(0, b"abc")["status"], "conflict")
        self.assertEqual(self.call("complete")["status"], "digest_mismatch")
        self.assertEqual(self.call("cancel")["status"], "cancelled")
        self.assertEqual(self.call("cancel")["status"], "missing")
        self.assertEqual(list((self.home / ".gway-uploads").iterdir()), [])

    def test_scope_target_and_revocation(self):
        self.sessions.revoke(self.sid)
        with self.assertRaises(PermissionError):
            self.call("begin")
        self.sid = self.sessions.register(token=self.read, audience=self.node)
        with self.assertRaises(PermissionError):
            self.call("begin")
        self.sid = self.sessions.register(token=self.token, audience=self.node)
        self.row["execute_eligible"] = False
        with self.assertRaises(PermissionError):
            self.call("begin")
        with self.assertRaises(PermissionError):
            self.call("begin", node="gway-098")
        self.assertEqual(self.calls, 0)
        self.assertFalse((self.home / ".gway-uploads").exists())

    def test_bounds_and_no_path_selection(self):
        for fields in (dict(destination="../bad"), dict(size=True), dict(size=upload.MAX_SIZE+1),
                       dict(path="/etc/test"), dict(sha256="x"*64), dict(request_id="../")):
            with self.subTest(fields=fields), self.assertRaises(ValueError):
                self.call("begin", **fields)
        for data in (b"", b"abcd", b"a", b"x"*(upload.CHUNK+1)):
            with self.assertRaises(ValueError):
                self.append(0, data)
        self.assertEqual(self.calls, 0)
        with patch.object(storage, "_space", return_value=False):
            self.assertEqual(self.call("begin")["status"], "capacity")
        root = self.home / ".gway-uploads"
        root.chmod(0o755)
        self.assertEqual(self.call("begin")["status"], "storage_error")
        root.rmdir()
        root.symlink_to(self.home)
        self.assertEqual(self.call("begin")["status"], "storage_error")

    def test_published_file_is_never_overwritten_or_cancelled(self):
        self.call("begin")
        self.append(0, b"abc")
        done = self.call("complete")
        self.assertEqual(self.call("cancel")["status"], "complete")
        self.assertEqual(self.call("begin", sha256="0"*64)["status"], "conflict")
        self.assertEqual((self.home / done["path"]).read_bytes(), b"abc")
        with patch.object(upload.sys, "platform", "win32"):
            self.assertEqual(self.call("status")["status"], "unsupported")

    def test_cli_resume_and_other_principal_cannot_cancel(self):
        from gway_remote.upload_client import transfer
        data = b"z" * (upload.CHUNK + 1)
        self.args.update(size=len(data), sha256=hashlib.sha256(data).hexdigest())
        self.call("begin")
        self.append(0, data[:-1])
        another = upload.transfer_key("other", self.node, self.args["request_id"])
        self.assertEqual(upload.receive(dict(self.args, action="cancel"), another)["status"], "missing")
        source = self.home / "synthetic"
        source.write_bytes(data)
        with source.open("rb") as stream:
            result = transfer(stream, self.node, self.args["request_id"],
                              call=lambda args: self.call(args["action"], **{k: v for k, v in args.items() if k != "action"}))
        self.assertEqual(result["status"], "complete")
        self.assertEqual((self.home / result["path"]).read_bytes(), data)

    def test_untrusted_wire_and_capacity(self):
        payload = dict(operation="file_upload", key="e"*64, node=self.node,
                       request_id=self.args["request_id"], upload=dict(self.args, action="begin"))
        with self.assertRaises(PermissionError):
            serve_one(canonical(payload), hostname=self.node)
        with patch.object(storage, "MAX_TRANSFERS", 1):
            self.call("begin")
            self.assertEqual(self.call("begin", request_id="f"*32)["status"], "capacity")
            self.assertEqual(self.call("status")["offset"], 0)

    def test_linked_partial_cannot_change_unrelated_bytes(self):
        self.call("begin")
        path = next((self.home / ".gway-uploads").glob("*/*.part"))
        unrelated = self.home / "unrelated"
        unrelated.write_bytes(b"safe")
        path.unlink()
        path.symlink_to(unrelated)
        self.assertEqual(self.append(0, b"abc")["status"], "storage_error")
        self.assertEqual(self.call("cancel")["status"], "storage_error")
        self.assertEqual(unrelated.read_bytes(), b"safe")
