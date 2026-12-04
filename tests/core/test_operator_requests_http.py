"""Exercise the actual loopback gateway with synthetic console credentials."""
from datetime import datetime, timedelta, timezone
from pathlib import Path
import http.client
import json
import tempfile
import threading
import unittest

from gway_remote.mcp_bearer import BearerRegistry, BearerVerifier
from gway_remote.mcp_bearer_gateway import make_server
from gway_remote.operator_requests import OperatorRequestStore
from gway_remote.operator_requests_http import OperatorRequestAPI, PATH, PUBLISH, RESPOND, MOBILE_OPERATOR

ID = "a" * 32


class OperatorRequestHTTPTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        registry = BearerRegistry(root / "auth.sqlite")
        self.verifier = BearerVerifier(registry.path)
        self.producer = registry.issue(scope=PUBLISH, operator_approved=True)
        self.operator = registry.issue(scope=RESPOND, operator_approved=True)
        self.other = registry.issue(scope=RESPOND, operator_approved=True)
        self.read = registry.issue()
        self.execute = registry.issue(scope="gway:execute", operator_approved=True)
        self.feed = registry.issue(scope="gway:feed-publish", operator_approved=True)
        self.registry = registry
        self.pid, self.oid, self.xid = [token.split("_")[1] for token in (self.producer, self.operator, self.other)]
        self.grants = {self.pid: {"enabled": True, "role": "producer", "responder": self.oid},
                       self.oid: {"enabled": True, "role": "responder"},
                       self.xid: {"enabled": True, "role": "responder"}}
        self.now = datetime(2026, 12, 2, tzinfo=timezone.utc)
        self.store = OperatorRequestStore(root / "requests.sqlite", clock=lambda: self.now)
        api = OperatorRequestAPI(self.store, self.verifier, lambda: self.grants)
        self.server = make_server(("127.0.0.1", 0), self.verifier,
                                  "http://127.0.0.1:1/mcp", "synthetic", operator_requests=api)
        self.worker = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.worker.start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.worker.join, 5)
        self.addCleanup(self.server.shutdown)
        self.question = {"id": ID, "task_id": "thread-1", "title": "Question", "question": "What next?",
                         "choices": [{"id": "yes", "label": "Yes"}], "multiple": False, "allow_text": True,
                         "expires_at": (self.now + timedelta(hours=1)).isoformat()}
        self.answer = {"id": "b"*32, "selected": ["yes"], "text": None}

    def call(self, method, path, token, body=None, headers=None):
        conn = http.client.HTTPConnection(*self.server.server_address, timeout=5)
        try:
            h = {"Authorization": "Bearer " + token, **(headers or {})}
            if body is not None:
                h["Content-Type"] = "application/json"
                body = json.dumps(body) if not isinstance(body, str) else body
            conn.request(method, path, body, h)
            resp = conn.getresponse()
            return resp.status, json.loads(resp.read())
        finally:
            conn.close()

    def test_scope_and_role_isolation(self):
        for scope in (PUBLISH, RESPOND):
            with self.assertRaises(PermissionError):
                self.registry.issue(scope=scope)
            for token in (self.read, self.execute, self.feed):
                self.assertFalse(self.verifier.verify(token, required_scope=scope))
        for token in (self.operator, self.producer):
            for scope in ("gway:read", "gway:execute", "gway:feed-publish"):
                self.assertFalse(self.verifier.verify(token, required_scope=scope))
        for token in (self.read, self.execute, self.feed, self.operator):
            self.assertEqual(self.call("POST", PATH, token, self.question)[0], 403)
        self.assertEqual(self.call("POST", PATH, self.producer, self.question)[0], 201)
        path = PATH + "/" + ID
        self.assertEqual(self.call("GET", PATH, self.producer)[0], 403)
        self.assertEqual(self.call("GET", path, self.other)[0], 404)
        self.assertEqual(self.call("POST", path + "/answer", self.producer, self.answer)[0], 403)
        self.assertEqual(self.call("POST", path + "/answer", self.other, self.answer)[0], 404)
        self.assertEqual(self.call("POST", path + "/cancel", self.operator, {})[0], 403)
        self.assertEqual(self.call("GET", PATH, self.other)[1]["items"], [])
        self.assertEqual(len(self.call("GET", PATH, self.operator)[1]["items"]), 1)
        receipt = self.call("POST", path + "/answer", self.operator, self.answer)
        self.assertEqual(receipt[0], 200)
        self.assertEqual(self.call("POST", path + "/answer", self.operator, self.answer), receipt)
        self.assertEqual(self.call("GET", path, self.producer), receipt)
        self.assertEqual(self.call("POST", path + "/cancel", self.producer, {})[0], 409)

    def test_existing_identities_and_local_reply_isolation(self):
        feed_id = self.feed.split("_")[1]
        second = self.registry.issue(scope="gway:feed-publish", operator_approved=True)
        second_id = second.split("_")[1]
        api = self.server.operator_requests
        api.mobile_verify = lambda auth: auth == "Bearer mobile-test"
        feed_grants = {key: {"enabled": True, "source": "/nodes/gway-001", "nodes": ["gway-001"]} for key in (feed_id, second_id)}
        api.feed_grants = lambda: feed_grants
        self.grants[MOBILE_OPERATOR] = {"enabled": True, "role": "responder"}
        for key in (feed_id, second_id):
            self.grants[key] = {"enabled": True, "role": "producer", "responder": MOBILE_OPERATOR, "local_reply": True}
        self.assertEqual(self.call("POST", PATH, self.feed, self.question)[0], 201)
        second_request = {**self.question, "id": "c"*32}
        self.assertEqual(self.call("POST", PATH, second, second_request)[0], 201)
        self.assertEqual(len(self.call("GET", PATH, "mobile-test")[1]["items"]), 2)
        self.assertEqual(len(self.call("GET", PATH, self.feed)[1]["items"]), 1)
        self.assertEqual(self.call("POST", PATH+"/"+"c"*32+"/answer", self.feed, self.answer)[0], 404)
        self.assertEqual(self.call("POST", PATH, "mobile-test", self.question)[0], 403)
        self.assertEqual(self.call("GET", PATH, "invalid-mobile")[0], 403)
        self.grants[feed_id]["local_reply"] = False
        self.assertEqual(self.call("POST", PATH+"/"+ID+"/answer", self.feed, self.answer)[0], 403)
        self.assertEqual(self.call("POST", PATH+"/"+ID+"/answer", "mobile-test", self.answer)[0], 200)
        self.assertEqual(self.call("GET", PATH+"/"+ID, self.feed)[1]["state"], "answered")
        feed_grants[feed_id]["enabled"] = False
        self.assertEqual(self.call("GET", PATH+"/"+ID, self.feed)[0], 403)
        self.assertEqual(self.call("POST", PATH+"/"+"c"*32+"/answer", second, self.answer)[0], 200)

    def test_grant_reload_and_revocation(self):
        self.assertEqual(self.call("POST", PATH, self.producer, self.question)[0], 201)
        self.grants[self.oid]["enabled"] = False
        self.assertEqual(self.call("GET", PATH, self.operator)[0], 403)
        self.assertEqual(self.call("POST", PATH, self.producer, {**self.question, "id":"c"*32})[0], 403)
        self.grants[self.oid]["enabled"] = True
        self.registry.revoke(self.oid)
        self.assertEqual(self.call("GET", PATH, self.operator)[0], 403)

    def test_poll_expiry_and_late_answer(self):
        self.assertEqual(self.call("POST", PATH, self.producer, self.question)[0], 201)
        for _ in range(3):
            self.assertEqual(len(self.call("GET", PATH, self.operator)[1]["items"]), 1)
        self.now += timedelta(hours=1)
        status, page = self.call("GET", PATH, self.operator)
        self.assertEqual(status, 200)
        self.assertEqual(page["items"], [])
        self.assertEqual(self.call("POST", PATH+"/"+ID+"/answer", self.operator, self.answer)[0], 409)

    def test_invalid_and_disabled(self):
        self.assertEqual(self.call("POST", PATH, self.producer, '{"id":"x","id":"y"}')[0], 400)
        self.assertEqual(self.call("GET", PATH, self.operator, headers={"Origin": "https://example.invalid"})[0], 403)
        self.assertEqual(self.call("GET", PATH+"?limit=100", self.operator)[0], 400)
        self.assertEqual(self.call("POST", PATH, self.producer, {**self.question, "responder":self.xid})[0], 400)
        self.server.operator_requests = None
        self.assertEqual(self.call("GET", PATH, self.operator)[0], 404)
        self.assertEqual(self.call("POST", PATH, self.producer, self.question)[0], 404)


if __name__ == "__main__":
    unittest.main()
