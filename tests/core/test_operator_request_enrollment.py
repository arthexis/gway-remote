"""No real registry, tokens, grants or console enrollment used."""
import argparse
from contextlib import redirect_stdout, redirect_stderr
from io import StringIO
import json
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from gway_remote.cli.security import dispatch, register
from gway_remote.mcp_bearer import BearerRegistry
from gway_remote.operator_request_enrollment import _bind, _root_scope, bind_requests
from gway_remote.operator_requests_http import PUBLISH, RESPOND, MOBILE_OPERATOR
from gway_remote.lcd_sound_grant_store import load_operator_grants


class RequestConsoleTests(unittest.TestCase):
    def test_request_issue_requires_real_console_and_confirmation(self):
        for scope in (PUBLISH, RESPOND):
            args = SimpleNamespace(command="bearer", bearer_action="issue", scope=scope, days=1)
            for tty, confirmation in ((False, scope), (True, "no")):
                with patch("sys.stdin.isatty", return_value=tty), patch("sys.stdout.isatty", return_value=tty), \
                     patch("builtins.input", return_value=confirmation), \
                     patch("gway_remote.mcp_bearer_cli.assume_auth_identity") as auth, \
                     redirect_stderr(StringIO()), self.assertRaises(SystemExit):
                    dispatch(args, argparse.ArgumentParser())
                auth.assert_not_called()
            with redirect_stdout(StringIO()), redirect_stderr(StringIO()), \
                 patch("sys.stdin.isatty", return_value=True), patch("sys.stdout.isatty", return_value=True), \
                 patch("builtins.input", return_value=scope), \
                 patch("gway_remote.mcp_bearer_cli.assume_auth_identity"), \
                 patch("gway_remote.mcp_bearer.BearerRegistry") as registry:
                registry.return_value.issue.return_value = "synthetic"
                self.assertTrue(dispatch(args, argparse.ArgumentParser()))
                registry.return_value.issue.assert_called_once_with(scope=scope, lifetime=86400, operator_approved=True)

    def test_bind_requires_tty_root_and_explicit_confirmation(self):
        args = SimpleNamespace(command="bearer", bearer_action="bind-requests",
                               producer_id="a"*24, responder_id="b"*24)
        for tty, uid, confirm in ((False, 0, "bind-requests"), (True, 1000, "bind-requests"),
                                  (True, 0, "no")):
            with patch("sys.stdin.isatty", return_value=tty), patch("sys.stdout.isatty", return_value=tty), \
                 patch("os.geteuid", return_value=uid), patch("builtins.input", return_value=confirm), \
                 patch("gway_remote.operator_request_enrollment.bind_requests") as bind, \
                 redirect_stderr(StringIO()), self.assertRaises(SystemExit):
                dispatch(args, argparse.ArgumentParser())
            bind.assert_not_called()

    def test_scope_and_binding_are_exact_and_idempotent(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            registry = BearerRegistry(root / "auth.sqlite")
            def issue(scope, **kw):
                return registry.issue(scope=scope, operator_approved=True, **kw).split("_")[1]
            producer, responder, other = issue(PUBLISH), issue(RESPOND), issue(RESPOND)
            child = issue(PUBLISH, parent_id=producer)
            for bad, scope in ((producer, RESPOND), (responder, PUBLISH), (child, PUBLISH)):
                with self.assertRaises(PermissionError):
                    _root_scope(registry.path, bad, scope)
            grant = root / "grants.json"
            grant.write_text('{"schema":1,"grants":{}}')
            grant.chmod(0o640)
            with patch("gway_remote.operator_request_enrollment.load_operator_grants",
                       side_effect=lambda path, **kw: load_operator_grants(path, expected_owner=os.getuid(), **kw)), \
                 patch("gway_remote.operator_request_enrollment.grp.getgrnam",
                       return_value=SimpleNamespace(gr_gid=os.getgid())), \
                 patch("gway_remote.operator_request_enrollment.os.fchown"):
                self.assertTrue(_bind(producer, responder, registry.path, grant))
                snapshot = grant.read_bytes()
                self.assertFalse(_bind(producer, responder, registry.path, grant))
                self.assertEqual(grant.read_bytes(), snapshot)
                with self.assertRaises(PermissionError):
                    _bind(producer, other, registry.path, grant)
                self.assertEqual(grant.read_bytes(), snapshot)
                registry.revoke(responder)
                with self.assertRaises(PermissionError):
                    _bind(producer, responder, registry.path, grant)
            self.assertEqual(grant.stat().st_mode & 0o777, 0o640)

    def test_existing_feed_binding_does_not_issue_credentials(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            registry = BearerRegistry(root / "auth.sqlite")
            producer = registry.issue(scope="gway:feed-publish", operator_approved=True).split("_")[1]
            grant = root / "grants.json"
            grant.write_text('{"schema":1,"grants":{}}')
            grant.chmod(0o640)
            feed = {producer: {"enabled": True, "source": "/nodes/gway-001", "nodes": ["gway-001"]}}
            with patch("gway_remote.operator_request_enrollment.load_feed_grants", return_value=feed), \
                 patch("gway_remote.operator_request_enrollment.load_operator_grants",
                       side_effect=lambda path, **kw: load_operator_grants(path, expected_owner=os.getuid(), **kw)), \
                 patch("gway_remote.operator_request_enrollment.grp.getgrnam",
                       return_value=SimpleNamespace(gr_gid=os.getgid())), \
                 patch("gway_remote.operator_request_enrollment.os.fchown"):
                self.assertTrue(_bind(producer, MOBILE_OPERATOR, registry.path, grant, local_reply=True))
                rows = json.loads(grant.read_text())["grants"]
                self.assertEqual(rows[producer], {"enabled": True, "role": "producer",
                    "responder": MOBILE_OPERATOR, "local_reply": True})
                self.assertFalse(_bind(producer, MOBILE_OPERATOR, registry.path, grant, local_reply=True))
                with self.assertRaises(PermissionError):
                    _bind(producer, MOBILE_OPERATOR, registry.path, grant)
                feed[producer]["enabled"] = False
                with self.assertRaises(PermissionError):
                    _bind(producer, MOBILE_OPERATOR, registry.path, grant, local_reply=True)

    def test_nonroot_binding_rejected_before_access(self):
        with patch("os.geteuid", return_value=1000), self.assertRaises(PermissionError):
            bind_requests("a"*24, "b"*24)


if __name__ == "__main__":
    unittest.main()
