"""Exercise the pinned 001 request shape without SSH or an attached phone."""
import json
import subprocess
import sys
import unittest
from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import patch

from gway_remote import android_path_timing as timing, mcp_android
from gway_remote.mcp_node_providers import NodeProviderError
from gway_remote.mcp_provider_transport import ProviderTransport
from gway_remote.mcp_source_registry import SourceRegistration
from gway_remote.node_exec_protocol import serve_one

NODE = "gway-001"
REG = SourceRegistration(
    source_id="android", revision="a" * 40, executable="/usr/bin/python3",
    argv=("/usr/bin/python3",), run_as="arthe", enabled=True)
KEY = next(t for t in mcp_android.TOOLS if t["name"] == "key")
STATUS = next(t for t in mcp_android.TOOLS if t["name"] == "status")


class AndroidPathTests(unittest.TestCase):
    def exchange(self, args, *, tool="key", node=NODE, scope="execute",
                 catalog=(KEY, STATUS), correlated=True):
        calls = []
        result = {"content": [{"type": "text", "text": "{}"}]}
        observed = {}

        def forward(payload):
            observed["envelope"] = serve_one(json.dumps(payload).encode(), hostname=node)
            return (observed["envelope"] if correlated else
                    {**observed["envelope"], "request_id": "f" * 32})

        class Session:
            def __init__(self, registration, timeout, **options):
                calls.append("spawn")

            def __enter__(self):
                return self

            def __exit__(self, *_):
                pass

            def initialize(self):
                calls.append("initialize")

            def request(self, rid, method, params):
                calls.append(method)
                if method == "tools/list":
                    return {"tools": list(catalog)}
                return {**result, "_meta": {
                    "gway.android_path_timing": {"usb_ms": 230, "usb_input_ms": 212, "usb_calls": 1}}}

        class Transport:
            def __init__(self):
                self.node = SimpleNamespace(node=node)

            def invoke(self, payload):
                return forward(payload)

        with (patch("gway_remote.node_exec_protocol.require_account"),
              patch("gway_remote.mcp_installed_providers.discover_installed_providers",
                    return_value=[REG]),
              patch("gway_remote.mcp_node_providers._node_registration", side_effect=lambda r: r),
              patch("gway_remote.mcp_source_stdio._Session", Session),
              timing.collect() as stages):
            try:
                output = ProviderTransport(Transport()).invoke(node, {
                    "operation": "provider_read" if scope == "read" else "provider_call",
                    "provider": "android", "tool": tool, "arguments": args}, trusted_scope=scope)
            except NodeProviderError as exc:
                return exc, calls, stages
        self.assertEqual(output, result)
        return observed["envelope"], calls, stages

    def test_key_one_session_with_private_correlated_stages(self):
        envelope, calls, stages = self.exchange({"key": "WAKEUP"})
        self.assertEqual(calls, ["spawn", "initialize", "tools/list", "tools/call"])
        self.assertEqual(envelope["android_timing"]["usb_ms"], 230)
        self.assertEqual(stages["usb_calls"], 1)
        self.assertEqual(set(stages), timing.NODE_FIELDS | {"forward_transport_ms"})

    def test_status_one_session_under_either_credential(self):
        for scope in ("read", "execute"):
            with self.subTest(scope=scope):
                _, calls, _ = self.exchange({}, tool="status", scope=scope)
                self.assertEqual(calls, ["spawn", "initialize", "tools/list", "tools/call"])

    def test_android_status_never_calls_a_missing_or_write_declaration(self):
        write = {**STATUS, "annotations": {"readOnlyHint": False}}
        for catalog in ([KEY], [write], [STATUS, STATUS]):
            with self.subTest(catalog=catalog):
                exc, calls, _ = self.exchange({}, tool="status", scope="read", catalog=catalog)
                self.assertIsInstance(exc, NodeProviderError)
                self.assertEqual(calls, ["spawn", "initialize", "tools/list"])

    def test_denies_read_key_before_start_even_if_misdeclared(self):
        forged = {**KEY, "annotations": {"readOnlyHint": True}}
        exc, calls, _ = self.exchange({"key": "HOME"}, scope="read", catalog=[forged])
        self.assertEqual(exc.code, "permission_denied")
        self.assertEqual(calls, [])

    def test_no_dispatch_if_scope_changed_or_declaration_missing_or_duplicate(self):
        forged = {**KEY, "annotations": {"readOnlyHint": True}}
        for catalog in ([forged], [STATUS], [KEY, KEY]):
            with self.subTest(catalog=catalog):
                exc, calls, _ = self.exchange({"key": "BACK"}, catalog=catalog)
                self.assertIsInstance(exc, NodeProviderError)
                self.assertNotIn("tools/call", calls)

    def test_other_keys_and_node_keep_original_two_sessions(self):
        for node, key in [(NODE, "ENTER"), (NODE, "SLEEP"), ("gway-002", "HOME")]:
            with self.subTest(node=node, key=key):
                envelope, calls, stages = self.exchange({"key": key}, node=node)
                self.assertEqual(calls.count("spawn"), 2)
                self.assertEqual(calls.count("tools/call"), 1)
                self.assertNotIn("android_timing", envelope)
                self.assertEqual(stages, {})

    def test_uncorrelated_metrics_not_used(self):
        _, calls, stages = self.exchange({"key": "WAKEUP"}, correlated=False)
        self.assertEqual(calls.count("tools/call"), 1)
        self.assertEqual(stages, {})

    def test_actual_usb_marks_are_private_and_bounded(self):
        def simulate(argv, **kwargs):
            if argv[1] == "devices":
                data = b"List of devices attached\nFAKE123 device usb:1-1\n"
            else:
                data = b""
            return subprocess.CompletedProcess(argv, 0, data, b"")

        with (patch.object(mcp_android, "_device_session", return_value=nullcontext()),
              patch.object(mcp_android.diagnostics, "invocation", return_value=nullcontext()),
              patch.object(mcp_android, "Device", return_value=mcp_android.Device(run=simulate))):
            output = mcp_android.call_tool("key", {"key": "WAKEUP"}, invocation_id="b" * 32)
            direct = mcp_android.call_tool("key", {"key": "WAKEUP"})
        self.assertEqual(output["_meta"]["gway.android_path_timing"]["usb_calls"], 2)
        self.assertNotIn("_meta", direct)
        self.assertNotIn("FAKE123", str(output))

    def test_lazy_release_dependency_in_fresh_interpreter(self):
        subprocess.run([sys.executable, "-c",
                        "import sys; import gway_remote.mcp_android; "
                        "assert 'gway_remote.android_release_status' not in sys.modules"],
                       check=True, timeout=10)


if __name__ == "__main__":
    unittest.main()
