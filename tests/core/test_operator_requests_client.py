import contextlib
from datetime import datetime, timedelta, timezone
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock

from gway_remote.operator_requests_cli import main
from gway_remote.operator_requests_client import RequestClient, RequestClientError, load_config, expiry
from gway_remote.operator_requests_mcp import dispatch, serve
from gway_remote.notify_cli import main as notify

ID = "a"*32


class OperatorRequestClientTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.token = root / "token"
        self.token.write_text("gwr_" + "b"*24 + "_synthetic")
        self.token.chmod(0o600)
        self.file = root / "config.json"
        self.config = {"endpoint": "https://example.invalid/api/operator-requests",
                       "token_file": str(self.token), "role": "producer"}
        self.file.write_text(json.dumps(self.config))
        self.file.chmod(0o600)
        self.question = {"id": ID, "task_id": "thread-1", "title": "Deploy", "question": "Where?",
                         "choices": [{"id": "yes", "label": "Yes"}], "multiple": False,
                         "allow_text": True, "expires_at": expiry("1h")}
        self.record = {"seq": 1, "request": self.question, "state": "pending",
                       "created_at": expiry("1s"), "resolved_at": None, "answer": None}

    def test_transport_and_receipt(self):
        response = Mock()
        response.status = 201
        response.read.return_value = json.dumps(self.record).encode()
        opener = Mock()
        opener.open.return_value.__enter__ = Mock(return_value=response)
        opener.open.return_value.__exit__ = Mock(return_value=False)
        client = RequestClient(load_config(self.file), opener=opener)
        self.assertEqual(client.create(self.question), self.record)
        req = opener.open.call_args.args[0]
        self.assertEqual(req.full_url, self.config["endpoint"])
        self.assertEqual(req.get_method(), "POST")
        self.assertEqual(json.loads(req.data), self.question)
        self.assertEqual(opener.open.call_args.kwargs["timeout"], 4)
        with self.assertRaises(PermissionError):
            client.pending()
        with self.assertRaises(ValueError):
            client.get("../other")
        response.read.return_value = json.dumps({**self.record, "request": {**self.question, "title": "altered"}}).encode()
        with self.assertRaises(ValueError):
            client.create(self.question)

    def test_private_configuration(self):
        for endpoint in ("http://example.invalid/api/operator-requests",
                         "https://example.invalid/api/operator-requests?x=1",
                         "https://u:p@example.invalid/api/operator-requests"):
            self.file.write_text(json.dumps({**self.config, "endpoint": endpoint}))
            with self.assertRaises(ValueError):
                load_config(self.file)
        self.file.write_text(json.dumps(self.config))
        self.file.chmod(0o644)
        with self.assertRaises(PermissionError):
            load_config(self.file)

    def test_cli_and_notify_compatibility(self):
        client = Mock()
        client.create.return_value = self.record
        args = ["Deploy", "--message", "Where?", "--task-id", "thread-1",
                "--choice", "yes:Yes", "--allow-text", "--id", ID,
                "--expires-at", self.question["expires_at"]]
        stdout, stderr = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            self.assertEqual(main(["create", *args], config_path=self.file,
                                  client_factory=lambda config: client), 0)
            self.assertEqual(notify(args, request_client=client), 0)
        self.assertEqual(client.create.call_count, 2)
        self.assertEqual(client.create.call_args.args[0], self.question)
        self.assertIn(ID, stderr.getvalue())
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(main(["create", *args[:-2]], config_path=self.file,
                                  client_factory=lambda config: client), 1)
        self.assertEqual(client.create.call_count, 2)

    def test_cli_explicit_responder_config_does_not_replace_default(self):
        alternate = self.file.with_name("responder.json")
        config = {**self.config, "role": "responder"}
        alternate.write_text(json.dumps(config))
        alternate.chmod(0o600)
        client = Mock()
        client.pending.return_value = {"items": []}
        factory = Mock(return_value=client)
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(main(["--config", str(alternate), "pending"], config_path=self.file,
                                  client_factory=factory), 0)
        factory.assert_called_once_with(config)
        self.assertEqual(load_config(self.file)["role"], "producer")

    def test_wait_is_bounded_and_nonmutating(self):
        client = RequestClient(self.config)
        client.get = Mock(return_value=self.record)
        ticks = [0]
        def sleep(seconds):
            ticks[0] += seconds
        result = client.wait(ID, 11, clock=lambda: ticks[0], sleep=sleep)
        self.assertEqual(result["state"], "pending")
        self.assertEqual(ticks[0], 11)
        self.assertEqual(client.get.call_count, 4)
        with self.assertRaises(ValueError):
            client.wait(ID, 3601)

    def test_mcp_role_catalog_and_replay(self):
        client = Mock()
        client.config = self.config
        client.create.return_value = self.record
        tools = dispatch(client, "tools/list", {})["tools"]
        self.assertEqual({t["name"] for t in tools}, {"request_create", "request_get", "request_cancel"})
        with self.assertRaises(ValueError):
            dispatch(client, "tools/call", {"name": "request_answer", "arguments": {}})
        result = dispatch(client, "tools/call", {"name": "request_create", "arguments": self.question})
        self.assertFalse(result["isError"])
        client.create.assert_called_once_with(self.question)
        client.create.side_effect = RequestClientError(409)
        result = dispatch(client, "tools/call", {"name": "request_create", "arguments": self.question})
        self.assertTrue(result["isError"])
        self.assertEqual(json.loads(result["content"][0]["text"])["http_status"], 409)
        client.config = {**self.config, "role": "responder"}
        self.assertEqual({t["name"] for t in dispatch(client, "tools/list", {})["tools"]},
                         {"request_pending", "request_get", "request_answer"})
        with self.assertRaises(ValueError):
            dispatch(client, "tools/call", {"name": "request_create", "arguments": self.question})

    def test_stdio(self):
        client = Mock()
        client.config = self.config
        source = io.BytesIO(b'{"jsonrpc":"2.0","id":1,"method":"tools/list"}\n'
                            b'{"jsonrpc":"2.0","method":"notifications/initialized"}\n'
                            b'{"jsonrpc":"2.0","id":2,"method":"tools/call","params":{"name":"request_answer","arguments":{}}}\n')
        target = io.StringIO()
        serve(client, source, target)
        result = [json.loads(line) for line in target.getvalue().splitlines()]
        self.assertEqual(len(result), 2)
        self.assertEqual(result[0]["id"], 1)
        self.assertIn("tools", result[0]["result"])
        self.assertEqual(result[1]["error"]["code"], -32602)


if __name__ == "__main__":
    unittest.main()
