from concurrent.futures import ThreadPoolExecutor
import hashlib
from http.client import HTTPException, HTTPSConnection
import json
from pathlib import Path
import ssl
import subprocess
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

from gway_remote import agentops_status_channel as sc
from gway_remote.mcp_gateway_federation import FederatedProviders


class RoutingTests(unittest.TestCase):
    def setUp(self):
        self.ssh = Mock()
        self.fed = FederatedProviders(transport=self.ssh, nodes=lambda: ("gway-001",), canonical=True)
        self.fed.agentops_status_channel = Mock()

    def test_only_explicit_canonical_status_eligible(self):
        for name, args in [
            ("agentops__status", {}),
            ("agentops__status", {"node": "gway-004"}),
            ("agentops__status", {"node": "gway-001", "query": "x"}),
            ("agentops__submit", {"node": "gway-001"}),
        ]:
            self.assertFalse(self.fed.can_direct_agentops_status(name, args))
        self.assertTrue(self.fed.can_direct_agentops_status("agentops__status", {"node": "gway-001"}))

    def test_disabled_and_not_dispatched_use_exact_ssh_read(self):
        self.fed.agentops_status_channel.call.side_effect = sc.NotDispatched
        self.fed.direct_agentops_status()
        self.fed.agentops_status_channel = None
        self.fed.direct_agentops_status()
        self.assertEqual(self.ssh.invoke.call_count, 2)
        self.ssh.invoke.assert_called_with("gway-001", {
            "operation": "provider_read", "provider": "agentops",
            "tool": "status", "arguments": {},
        }, trusted_scope="read")

    def test_delivered_or_rejected_request_is_not_replayed_by_ssh(self):
        for error in (TimeoutError, RuntimeError, ValueError, PermissionError):
            self.fed.agentops_status_channel.call.side_effect = error
            with self.assertRaises(error):
                self.fed.direct_agentops_status()
        self.ssh.invoke.assert_not_called()

    def test_node_removed_or_principal_bound_never_uses_channel(self):
        with patch("gway_remote.mcp_principal_admission.owner_bound", return_value=True):
            with self.assertRaises(PermissionError):
                self.fed.direct_agentops_status()
        self.fed.nodes = lambda: ()
        with self.assertRaises(ValueError):
            self.fed.direct_agentops_status()
        self.fed.agentops_status_channel.call.assert_not_called()
        self.ssh.invoke.assert_not_called()

    def test_listener_is_off_by_default_and_rejects_unenrolled_node(self):
        self.assertIsNone(sc.start_listener(self.fed, {}))
        self.fed.nodes = lambda: ()
        with self.assertRaises(ValueError):
            sc.start_listener(self.fed, {"GWAY_AGENTOPS_STATUS_CHANNEL": "1"})

    def test_production_peer_requires_the_live_private_wireguard_route(self):
        fixture = {
            ("-details", "link", "show", "dev", "gway"): [
                {"flags": ["UP"], "linkinfo": {"info_kind": "wireguard"}}],
            ("-4", "addr", "show", "dev", "gway"): [
                {"addr_info": [{"family": "inet", "local": "10.8.0.1"}]}],
            ("-4", "route", "get", "10.8.0.2"): [
                {"dev": "gway", "prefsrc": "10.8.0.1"}],
        }
        self.assertEqual(sc.private_wireguard_pair("10.8.0.1", "10.8.0.2",
                         inspect=lambda *args: fixture[args]), "10.8.0.2")
        for local, peer in (("192.0.2.1", "10.8.0.2"), ("10.8.0.1", "8.8.8.8"),
                            ("10.8.0.1", "10.8.0.1"), ("10.8.0.1", "")):
            with self.subTest(local=local, peer=peer), self.assertRaises(ValueError):
                sc.private_wireguard_pair(local, peer, inspect=lambda *args: fixture[args])
        fixture[("-4", "route", "get", "10.8.0.2")][0]["dev"] = "eth0"
        with self.assertRaises(ValueError):
            sc.private_wireguard_pair("10.8.0.1", "10.8.0.2", inspect=lambda *args: fixture[args])

    def test_worker_builds_only_the_existing_read_verb(self):
        rid = "a" * 32
        with patch("gway_remote.node_exec_protocol.serve_one",
                   return_value={"node": "gway-001", "request_id": rid, "result": {"ok": True}}) as run:
            self.assertEqual(sc._agentops_status(rid), {"ok": True})
        args, kwargs = run.call_args
        self.assertEqual(kwargs, {"trusted_relay": True})
        self.assertEqual(json.loads(args[0]), {"node": "gway-001", "request_id": rid,
            "operation": "provider_read", "provider": "agentops", "tool": "status", "arguments": {}})


class LoopbackTLS(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        directory = tempfile.TemporaryDirectory()
        cls.addClassCleanup(directory.cleanup)
        cls.path = Path(directory.name)
        def openssl(*args):
            subprocess.run(["openssl", *args], cwd=cls.path, check=True,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=10)
        openssl("req", "-x509", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:P-256",
                "-nodes", "-days", "1", "-subj", "/CN=Test CA", "-keyout", "ca.key", "-out", "ca.pem")
        for name, ext in (("server", "extendedKeyUsage=serverAuth\nsubjectAltName=DNS:localhost\n"),
                          ("node", "extendedKeyUsage=clientAuth\n"),
                          ("other", "extendedKeyUsage=clientAuth\n")):
            openssl("req", "-new", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:P-256",
                    "-nodes", "-subj", f"/CN={name}", "-keyout", f"{name}.key", "-out", f"{name}.csr")
            (cls.path / "ext").write_text(ext)
            openssl("x509", "-req", "-in", f"{name}.csr", "-CA", "ca.pem", "-CAkey", "ca.key",
                    "-CAcreateserial", "-days", "1", "-extfile", "ext", "-out", f"{name}.pem")
        cls.pin = hashlib.sha256(ssl.PEM_cert_to_DER_cert((cls.path / "node.pem").read_text())).hexdigest()

    def setUp(self):
        self.channel = sc.StatusChannel(workers=1, poll_seconds=0.5, call_seconds=1)
        original_poll = self.channel.poll
        self.waiting = threading.Event()
        def notify(slot):
            # Signal under the exact condition lock; call() cannot see a
            # false-ready worker between the signal and insertion in poll().
            with self.channel._lock:
                self.waiting.set()
                return original_poll(slot)
        self.channel.poll = notify
        tls = sc.make_listener(("127.0.0.1", 0), self.channel,
            cert=self.path / "server.pem", key=self.path / "server.key",
            client_ca=self.path / "ca.pem", client_pin=self.pin)
        thread = threading.Thread(target=tls.serve_forever, kwargs={"poll_interval": 0.03})
        thread.start()
        self.addCleanup(thread.join, 2)
        self.addCleanup(tls.server_close)
        self.addCleanup(tls.shutdown)
        self.port = tls.server_address[1]

    def connect(self, name="node", host="localhost"):
        context = ssl.create_default_context(cafile=self.path / "ca.pem")
        if name is not None:
            context.load_cert_chain(self.path / (name + ".pem"), self.path / (name + ".key"))
        connection = HTTPSConnection(host, self.port, context=context, timeout=2)
        self.addCleanup(connection.close)
        return connection

    def exchange(self, connection, body):
        connection.request("POST", sc.PATH, json.dumps(body).encode())
        with connection.getresponse() as reply:
            return reply.status, reply.read()

    def test_same_tls_connection_can_deliver_two_status_reads(self):
        c = self.connect()
        with ThreadPoolExecutor() as pool:
            for n in (1, 2):
                self.waiting.clear()
                reply = pool.submit(self.exchange, c, {"poll": True})
                self.assertTrue(self.waiting.wait(2))
                pending = pool.submit(self.channel.call)
                status, raw = reply.result(2)
                self.assertEqual(status, 200)
                if n == 1:
                    peer = c.sock
                self.assertIs(c.sock, peer)
                rid = json.loads(raw)["request"]
                self.assertEqual(self.exchange(c, {"request": rid, "result": {"n": n}}), (204, b""))
                self.assertEqual(pending.result(2), {"n": n})

    def test_worker_session_executes_real_protocol_and_reconnects_without_replay(self):
        c = self.connect()
        entered = threading.Event()
        def read(_):
            entered.set()
            return {"ok": True}
        with ThreadPoolExecutor() as pool:
            worker = pool.submit(sc.worker_session, c, read, clock=lambda: 50 if entered.is_set() else 0)
            self.assertTrue(self.waiting.wait(2))
            self.assertEqual(self.channel.call(), {"ok": True})
            worker.result(2)

    def test_both_tls_trust_checks_are_required(self):
        for name, host in ((None, "localhost"), ("other", "localhost"), ("node", "127.0.0.1")):
            with self.subTest(name=name, host=host), self.assertRaises((HTTPException, OSError)):
                self.exchange(self.connect(name, host), {"poll": True})
        with self.assertRaises(sc.NotDispatched):
            self.channel.call()

    def test_no_generic_operations_or_unsolicited_result(self):
        for body in ({"tool": "submit"}, {"node": "gway-004", "poll": True},
                     {"poll": 1}, {"request": "a" * 32, "result": {"ok": True}}):
            self.assertEqual(self.exchange(self.connect(), body), (400, b""))
        with self.assertRaises(sc.NotDispatched):
            self.channel.call()

    def test_busy_worker_cannot_receive_another_job_or_accept_result_on_other_socket(self):
        c = self.connect()
        with ThreadPoolExecutor() as pool:
            reply = pool.submit(self.exchange, c, {"poll": True})
            self.assertTrue(self.waiting.wait(2))
            pending = pool.submit(self.channel.call)
            status, raw = reply.result(2)
            self.assertEqual(status, 200)
            rid = json.loads(raw)["request"]
            with self.assertRaises(sc.NotDispatched):
                self.channel.call()
            forged = {"request": rid, "result": {"ok": False}}
            self.assertEqual(self.exchange(self.connect(), forged), (400, b""))
            self.assertEqual(self.exchange(c, {"request": rid, "result": {"ok": True}}), (204, b""))
            self.assertEqual(pending.result(2), {"ok": True})

    def test_timeout_after_delivery_never_accepts_late_result(self):
        c = self.connect()
        with ThreadPoolExecutor() as pool:
            reply = pool.submit(self.exchange, c, {"poll": True})
            self.assertTrue(self.waiting.wait(2))
            pending = pool.submit(self.channel.call)
            _, raw = reply.result(2)
            with self.assertRaises(TimeoutError):
                pending.result(2)
            self.assertEqual(self.exchange(c, {"request": json.loads(raw)["request"],
                                               "result": {"ok": True}}), (400, b""))


if __name__ == "__main__":
    unittest.main()
