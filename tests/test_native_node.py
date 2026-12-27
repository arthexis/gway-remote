import base64
import contextlib
import hashlib
import io
import zipfile
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from gway_remote import native_node as node
from gway_remote.mcp_source_stdio import _Session, SourceProtocolError
from gway_remote.mcp_node_providers import NodeProviderError, _node_registration
from scripts.install_native import install

DEVICE = "test-node"
KEY = base64.b64encode(bytes(range(32))).decode()
REQUEST = dict(node=DEVICE, request_id="a"*32, operation="provider_list")
FAKE = """
import sys, json, os
assert 'GITHUB_TOKEN' not in os.environ
for line in sys.stdin:
    msg = json.loads(line)
    if 'id' not in msg:
        continue
    result = {'initialize': {'protocolVersion':'2025-03-26'},
              'tools/list': {'tools': [
                  {'name': name, 'annotations':{'readOnlyHint': name=='probe'},
                   'inputSchema': {'type':'object'}} for name in ['probe','act']]},
              'tools/call': {'content':[{'type':'text','text':'ok'}]}}[msg['method']]
    print(json.dumps(dict(jsonrpc='2.0', id=msg['id'], result=result)), flush=True)
"""


class NativeTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="node ü space ")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def test_install(self):
        env = dict(os.environ, HOME=str(self.root), LOCALAPPDATA=str(self.root))
        cmd = [sys.executable, "-I", "scripts/install_native.py"]
        for _ in range(2):
            subprocess.run(cmd, env=env, check=True)
        app, = self.root.rglob("node.pyz")
        with patch("scripts.install_native.os.replace", side_effect=OSError):
            with self.assertRaises(OSError):
                install(app.parent)
        status = subprocess.check_output([sys.executable, "-I", app, "status"], cwd=self.root)
        self.assertFalse(json.loads(status)["registered"])
        subprocess.run(cmd + ["--uninstall"], env=env, check=True)
        self.assertFalse(app.exists())

    def test_uninstall_rejects_redirected_root(self):
        from scripts.install_native import uninstall
        target = self.root / "node.pyz"
        target.write_bytes(b"untouched")
        link = self.root / "redirect"
        try:
            link.symlink_to(self.root, target_is_directory=True)
        except OSError:
            self.skipTest("directory symlink unavailable")
        with self.assertRaises(PermissionError):
            uninstall(link)
        self.assertEqual(target.read_bytes(), b"untouched")

    def test_registration_recovery(self):
        path = self.root / "identity.json"
        reply = dict(device=DEVICE, public_key=KEY, address="10.0.0.2/32", server_public_key=KEY,
                     server_tunnel_ip="10.0.0.1", server_endpoint="register.gelectriic.com:51820")
        token = "x"*32
        with patch.object(node.satellite, "_enroll", side_effect=[OSError(), reply]) as exchange:
            with self.assertRaises(OSError):
                node.register(path, DEVICE, KEY, token, KEY)
            self.assertNotIn(token, path.read_text())
            for _ in range(2):
                self.assertTrue(node.register(path, DEVICE, KEY, token, KEY)["registered"])
            with self.assertRaises(ValueError):
                node.register(path, "other-node", KEY, token, KEY)
            self.assertEqual(exchange.call_count, 2)

    def test_reconnect(self):
        output = io.StringIO()
        with patch.object(node, "handshake", side_effect=[OSError(), "recent"]), \
                patch.object(node.time, "sleep", side_effect=[None, KeyboardInterrupt]), \
                contextlib.redirect_stdout(output), self.assertRaises(KeyboardInterrupt):
            node.monitor(KEY)
        self.assertEqual([json.loads(s)["wireguard_handshake"]
                          for s in output.getvalue().splitlines()], ["unknown", "recent"])

    def fixture(self, source):
        script = self.root / "fake provider.py"
        script.write_text(source)
        interpreter = os.path.abspath(sys.executable)
        return node.SourceRegistration("tabletop", "b"*40, interpreter,
                                       (interpreter, "-I", str(script)), "current_user", True)

    def test_manifest(self):
        package = self.root / "tabletop.pyz"
        with zipfile.ZipFile(package, "w") as archive:
            archive.writestr("__main__.py", FAKE)
        manifest = dict(revision="b"*40, sha256=hashlib.sha256(package.read_bytes()).hexdigest())
        (self.root / "tabletop.json").write_text(json.dumps(manifest))
        self.assertTrue(node.dispatch(self.root, DEVICE, REQUEST)["result"]["providers"][0]["tools"])
        install(self.root)
        node.save(self.root / "identity.json", dict(device=DEVICE, registered=True))
        app = self.root / "node.pyz"
        call = dict(REQUEST, operation="provider_read", provider="tabletop", tool="probe", arguments={})
        result = subprocess.run([sys.executable, "-I", app, "rpc"], input=json.dumps(call),
                                text=True, capture_output=True, timeout=15)
        if os.name == "nt":
            import ctypes
            elevated = ctypes.windll.shell32.IsUserAnAdmin()
        else:
            elevated = False
        if elevated:
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("node_request_failed", result.stderr)
        else:
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(json.loads(result.stdout)["result"]["content"][0]["text"], "ok")
        package.write_bytes(b"changed")
        with self.assertRaises(ValueError):
            node.dispatch(self.root, DEVICE, REQUEST)

    def test_provider(self):
        with patch.object(node, "registrations", return_value=(self.fixture(FAKE),)), \
                patch.dict(os.environ, GITHUB_TOKEN="fake"):
            def rpc(**kwargs):
                return node.dispatch(self.root, DEVICE, {**REQUEST, **kwargs})
            self.assertTrue(rpc()["result"]["providers"][0]["tools"])
            call = dict(operation="provider_read", provider="tabletop", tool="probe", arguments={})
            self.assertIn("ok", str(rpc(**call)))
            call["tool"] = "act"
            with self.assertRaises(NodeProviderError):
                rpc(**call)
            call["operation"] = "provider_call"
            with self.assertRaises(PermissionError):
                rpc(**call)
            self.assertIn("ok", str(node.dispatch(self.root, DEVICE, {**REQUEST, **call}, execute=True)))

    def test_cancel_timeout(self):
        for error in (KeyboardInterrupt, SourceProtocolError):
            with self.assertRaises(error):
                with _Session(_node_registration(self.fixture("import time; time.sleep(30)")), .8) as session:
                    if error is KeyboardInterrupt:
                        raise KeyboardInterrupt()
                    session.initialize()
            self.assertIsNotNone(session.process.poll())


class BootstrapTests(unittest.TestCase):
    def test_one_action_and_interruption(self):
        from scripts import install_native as launcher
        from gway_remote.native_package import archive_bytes

        data = archive_bytes()
        token = "x" * 43
        url = ("https://register.gelectriic.com/v1/bootstrap/" + token
               + "#windows=" + hashlib.sha256(data).hexdigest())
        reply = dict(profile="windows-user-v1", device=DEVICE, public_key=KEY, server_key=KEY,
                     archive=base64.b64encode(data).decode())
        enrolled = dict(device=DEVICE, public_key=KEY, address="10.0.0.2/32", server_public_key=KEY,
                        server_tunnel_ip="10.0.0.1", server_endpoint="register.gelectriic.com:51820")
        with tempfile.TemporaryDirectory(prefix="user ü ") as tmp, \
                patch.object(launcher.socket, "gethostname", return_value=DEVICE.upper()), \
                patch.object(launcher, "local_key", return_value=KEY), \
                patch.object(launcher, "fetch", return_value=reply) as fetch, \
                patch.object(node.satellite, "_enroll", side_effect=[OSError(), enrolled]) as enroll:
            root = Path(tmp) / "GWay Remote"
            for bad in (url.replace("register.", "other."), url + "&extra"):
                with self.assertRaises(launcher.BootstrapError):
                    launcher.bootstrap(root, bad)
            fetch.assert_not_called()
            for change in (dict(device="other-node"), dict(public_key="wrong"), dict(archive="YQ==")):
                fetch.return_value = {**reply, **change}
                with self.assertRaises(launcher.BootstrapError):
                    launcher.bootstrap(root, url)
            self.assertFalse(root.exists())
            fetch.return_value = reply
            with self.assertRaises(OSError):
                launcher.bootstrap(root, url)
            launcher.bootstrap(root, url)
            self.assertEqual(enroll.call_count, 2)
            self.assertEqual(data, (root / "node.pyz").read_bytes())
            identity = (root / "identity.json").read_text()
            self.assertNotIn(token, identity)
            self.assertTrue(json.loads(identity)["registered"])
            with self.assertRaises(launcher.BootstrapError):
                launcher.bootstrap(root, url)
