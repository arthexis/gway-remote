"""Real loopback HTTP through MCP gateway to the existing enrollment owner."""
import json
import sqlite3
import tempfile
import threading
import unittest
from datetime import datetime, timedelta, timezone
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from gway_remote import node_metadata_mcp as metadata, node_registry_inventory as inventory
from gway_remote.mcp_bearer import BearerRegistry, BearerVerifier, COMBINED_SCOPE
from gway_remote.mcp_bearer_gateway import make_server
from gway_remote.watchtower_enrollment_http import make_handler


class OwnerMetadataHTTPTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.ledger = root / "ledger.sqlite"
        with sqlite3.connect(self.ledger) as db:
            db.executescript("""
                CREATE TABLE devices (device TEXT PRIMARY KEY, public_key TEXT, address TEXT, state TEXT);
                CREATE TABLE host_identities (device TEXT, wireguard_identity TEXT, host_public_key TEXT,
                   enrollment_binding TEXT, state TEXT, created_at TEXT, valid_until TEXT);
                CREATE TABLE host_identity_rotations (device TEXT, previous_host_public_key TEXT,
                   next_host_public_key TEXT, created_at TEXT, state TEXT);
            """)
            now = datetime.now(timezone.utc)
            db.execute("INSERT INTO devices VALUES (?,?,?,?)", ("gway-005","wg","10.90.0.5/32","active"))
            db.execute("INSERT INTO host_identities VALUES (?,?,?,?,?,?,?)",
                       ("gway-005","wg","host-key","binding","active",now.isoformat(),
                        (now + timedelta(days=1)).isoformat()))
        self.registry = BearerRegistry(root / "auth.sqlite")
        self.owner_root = self.registry.issue_operator(operator_approved=True)
        self.owner = self.registry.issue_oauth_pair(
            parent_id=self.owner_root.split("_", 2)[1], scope=COMBINED_SCOPE,
            client_id="metadata-test-client", expected_operator_mode=True)["access_token"]
        self.read = self.registry.issue()
        self.legacy = self.registry.issue(scope="gway:execute", operator_approved=True)
        self.verifier = BearerVerifier(self.registry.path)
        provisioner = SimpleNamespace(ledger=SimpleNamespace(path=self.ledger))
        self.owner_server = ThreadingHTTPServer(("127.0.0.1",0), make_handler(
            provisioner, public_url="https://register.gelectriic.com",
            wireguard_endpoint="example.invalid:51820", metadata_verifier=self.verifier))
        self.start(self.owner_server)
        self.gateway = make_server(("127.0.0.1",0), self.verifier,
                                   "http://127.0.0.1:19011/mcp","fixture", execution=Mock())
        self.start(self.gateway)
        p = patch.object(metadata,"OWNER_PORT",self.owner_server.server_port)
        p.start()
        self.addCleanup(p.stop)
        p = patch.object(inventory.os,"geteuid",return_value=0)
        p.start()
        self.addCleanup(p.stop)
        self.declaration = {"environment":"production","roles":["charging"],
                            "purpose":"Production charging","location":"Example site",
                            "maintenance_policy":"production-protected"}

    def start(self, server):
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(thread.join)
        self.addCleanup(server.shutdown)

    def post(self, port, path, token, body, extra=None):
        conn = HTTPConnection("127.0.0.1",port,timeout=5)
        try:
            headers = {"Authorization":"Bearer "+token,"Content-Type":"application/json",**(extra or {})}
            conn.request("POST",path,json.dumps(body),headers)
            result = conn.getresponse()
            raw = result.read()
            return result.status, json.loads(raw) if raw else None
        finally:
            conn.close()

    def call(self, token, args):
        return self.post(self.gateway.server_port,"/mcp",token,
                         {"jsonrpc":"2.0","id":1,"method":"tools/call",
                          "params":{"name":"node_metadata_set","arguments":args}})

    def test_owner_set_repeat_clear_and_denials(self):
        args = {"node":"gway-005","declaration":self.declaration}
        for token in (self.read,self.legacy):
            status, denied = self.call(token,args)
            self.assertEqual(status,200)
            self.assertTrue(denied["result"]["isError"])
            self.assertEqual(self.post(self.owner_server.server_port,metadata.INTERNAL_PATH,
                                       token,args)[0],403)
        self.assertEqual(inventory.build(self.ledger)["nodes"][0]["operational_metadata"]["status"],"unclassified")
        status, reply = self.call(self.owner,args)
        self.assertEqual(status,200)
        self.assertFalse(reply["result"].get("isError",False))
        first = json.loads(reply["result"]["content"][0]["text"])
        self.assertTrue(first["persisted"])
        self.assertEqual(first["operational_metadata"]["environment"],"production")
        self.assertEqual(inventory.build(self.ledger)["nodes"][0]["operational_metadata"],first["operational_metadata"])
        self.assertFalse(inventory.build(self.ledger)["nodes"][0]["execute_eligible"])
        self.assertEqual(json.loads(self.call(self.owner,args)[1]["result"]["content"][0]["text"]),first)
        self.assertEqual(self.post(self.owner_server.server_port,metadata.INTERNAL_PATH,
                                   self.owner,args,{"X-Forwarded-For":"127.0.0.1"})[0],403)
        self.assertTrue(self.call(self.owner,{"node":"gway-005","declaration":{**self.declaration,"token":"secret"}})[1]["result"]["isError"])
        self.gateway.execution.exec.assert_not_called()
        cleared = self.call(self.owner,{"node":"gway-005","declaration":None})[1]
        self.assertEqual(json.loads(cleared["result"]["content"][0]["text"])["operational_metadata"]["status"],"unclassified")
        self.assertTrue(self.registry.revoke(self.owner_root.split("_",2)[1]))
        self.assertEqual(self.call(self.owner,args)[0],401)
        self.assertEqual(self.post(self.owner_server.server_port,metadata.INTERNAL_PATH,self.owner,args)[0],403)
