import unittest
from unittest.mock import patch
from gway_remote.activity_feed_canary import FeedOnlyHandler, PORT
from gway_remote.android_feed_canary import _has_mapping, tunnel, MAPPING

class CanaryBoundaryTests(unittest.TestCase):
    def test_existing_mapping_is_never_replaced(self):
        with patch("gway_remote.android_feed_canary.field.adb",return_value="UsbFfs "+MAPPING+" "+MAPPING) as adb:
            with self.assertRaises(RuntimeError):
                with tunnel("fake"):
                    self.fail("must refuse")
            self.assertEqual(adb.call_count,1)

    def test_tunnel_rollback_even_after_failure(self):
        with patch("gway_remote.android_feed_canary.field.adb",side_effect=["","", "UsbFfs "+MAPPING+" "+MAPPING,"UsbFfs "+MAPPING+" "+MAPPING,"",""]) as adb:
            with self.assertRaises(ValueError):
                with tunnel("fake"):
                    raise ValueError("fixture")
            self.assertEqual(adb.call_args_list[4].args[1:4],("reverse","--remove",MAPPING))

    def test_fixed_loopback_contract(self):
        self.assertEqual(PORT,18443)
        self.assertFalse(_has_mapping("UsbFfs tcp:80 tcp:80"))


    def test_real_private_tls_and_denied_routes(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from urllib.request import Request, urlopen
        from urllib.error import HTTPError
        import ssl
        import json
        from gway_remote.activity_feed_canary import _private_session
        from gway_remote.android_feed_canary import synthetic
        with TemporaryDirectory() as temp:
            roots = [Path(temp)/role for role in ("central","producer","backup")]
            for root in roots:
                root.mkdir(mode=0o700)
            with patch("gway_remote.activity_feed_canary.PORT",0):
                with _private_session(roots) as state:
                    url = "https://127.0.0.1:" + str(state["port"])
                    tls = ssl.create_default_context(cafile=str(state["cert"]))
                    with patch("gway_remote.android_feed_canary.PORT",state["port"]):
                        synthetic(state)
                    with urlopen(Request(url+"/api/feed/events",headers={
                            "Authorization":"Bearer "+state["reader"]}),context=tls,timeout=5) as response:
                        self.assertEqual(len(json.load(response)["items"]),1)
                    for path, token, code in (("/mcp",state["reader"],404),
                            ("/api/feed/events",state["writer"],401)):
                        with self.assertRaises(HTTPError) as failure:
                            urlopen(Request(url+path,headers={"Authorization":"Bearer "+token}),
                                    context=tls,timeout=5)
                        self.assertEqual(failure.exception.code,code)
                        failure.exception.close()
            self.assertTrue(all(not list(root.iterdir()) for root in roots))

    def test_changed_mapping_is_not_removed(self):
        owned = "UsbFfs "+MAPPING+" "+MAPPING
        changed = "UsbFfs "+MAPPING+" tcp:9999"
        with patch("gway_remote.android_feed_canary.field.adb",side_effect=["","",owned,changed]) as adb:
            with self.assertRaisesRegex(RuntimeError,"ownership changed"):
                with tunnel("fake"):
                    pass
            self.assertEqual(adb.call_count,4)

    def test_existing_private_state_blocks(self):
        from gway_remote.android_feed_canary import _require_empty_seed
        from types import SimpleNamespace
        with patch("gway_remote.android_feed_canary._private_command",
                   return_value=SimpleNamespace(returncode=0,stdout=b"10001\n")), \
             patch("gway_remote.android_feed_canary._absent",return_value=False):
            with self.assertRaisesRegex(RuntimeError,"refusing overwrite"):
                _require_empty_seed("fake")

    def test_push_session_is_reader_and_device_scoped_over_tls(self):
        import json
        import ssl
        from datetime import datetime, timezone
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from threading import Event
        from urllib.error import HTTPError
        from urllib.request import Request, urlopen
        from unittest.mock import Mock
        from gway_remote.activity_feed_canary import _private_session
        from gway_remote.mobile_feed_push import PATH

        delivered = Event()
        def send(*args):
            delivered.set()
            return "sent"

        sender = Mock(side_effect=send)
        binding, token = "a" * 32, "fcm_" + "b" * 32
        with TemporaryDirectory() as tmp:
            roots = [Path(tmp) / role for role in ("central", "producer", "backup")]
            for root in roots:
                root.mkdir(mode=0o700)
            with patch("gway_remote.activity_feed_canary.PORT", 0):
                with _private_session(roots, lab_sender=sender, lab_binding=binding) as state:
                    base = f"https://127.0.0.1:{state['port']}"
                    ctx = ssl.create_default_context(cafile=str(state["cert"]))
                    def request(path, bearer, data=None, principal=None):
                        headers = {"Authorization": "Bearer " + bearer}
                        if data is not None:
                            headers["Content-Type"] = "application/json"
                        if principal:
                            headers["X-Gway-Feed-Principal"] = principal
                        return urlopen(Request(base + path, headers=headers,
                                               data=json.dumps(data).encode() if data is not None else None),
                                       context=ctx, timeout=5)
                    for bearer, device, code in ((state["writer"], binding, 401),
                                                 (state["reader"], "c" * 32, 403)):
                        with self.assertRaises(HTTPError) as failed:
                            request(PATH, bearer, {"binding": device, "token": token})
                        self.assertEqual(failed.exception.code, code)
                        failed.exception.close()
                    with request(PATH, state["reader"], {"binding": binding, "token": token}) as response:
                        self.assertEqual(response.status, 200)
                    event = {"specversion": "1.0", "id": "watch-lab-1", "source": state["source"],
                             "time": datetime.now(timezone.utc).isoformat(),
                             "type": state["event_type"], "data": {"category": "notification",
                             "severity": "info", "node": "gway-001", "title": "MUD watch",
                             "summary": "Exact configured lab message"}}
                    for expected in (201, 200):
                        with request("/api/feed/events", state["writer"], event, state["principal"]) as response:
                            self.assertEqual(response.status, expected)
                    with request("/api/feed/events", state["reader"]) as response:
                        items = json.load(response)["items"]
                        self.assertEqual([x["event"]["data"]["summary"] for x in items],
                                         ["Exact configured lab message"])
                    self.assertTrue(delivered.wait(4))
                sender.assert_called_once_with(token, binding)
                self.assertTrue(all(not list(root.iterdir()) for root in roots))
