import json
import unittest
from unittest.mock import patch
from gway_remote import mobile, mobile_liturgia

class MobileLiturgiaTests(unittest.TestCase):
    def test_catalog_and_read_scope(self):
        entry = next(x for x in mobile.commands() if x["name"] == "liturgia-read")
        self.assertTrue(entry["read_only"])
        payload = {"schema_version": 1, "items": []}
        with patch.object(mobile_liturgia, "discover_installed_providers", return_value=()) as discover, patch.object(mobile_liturgia, "provider_call", return_value={"content": [{"type": "text", "text": json.dumps(payload)}]}) as call:
            self.assertEqual(mobile.execute("liturgia-read", {"tool": "translations", "arguments": {}}), payload)
            call.assert_called_once_with((), provider="liturgia", tool="translations", arguments={}, authorized_scope="read")

    def test_no_arbitrary_provider_or_scope(self):
        for params in ({"tool": "delete", "arguments": {}}, {"tool": "search", "arguments": {}, "provider": "odoo"}, {"tool": "search", "arguments": {}, "scope": "execute"}):
            with self.assertRaises(ValueError):
                mobile_liturgia.read(params)

    @patch.object(mobile_liturgia, "discover_installed_providers", return_value=())
    @patch.object(mobile_liturgia, "provider_call")
    def test_hours_read_only(self, call, discover):
        for tool, field in (("hours", "hours"), ("hours_coverage", "dates")):
            args = {"day": "2026-12-24", "hour": "vespers"} if tool == "hours" else {}
            request = {"tool": tool, "arguments": args}
            data = {"schema_version": 1, "source": None, "status": "provider_disabled", field: []}
            def respond():
                call.return_value = {"content": [{"type": "text", "text": json.dumps(data)}]}
                return mobile.execute("liturgia-read", request)
            self.assertEqual(respond(), data)
            call.assert_called_with((), provider="liturgia", tool=tool, arguments=args,
                                    authorized_scope="read")
            data.update(source="synthetic", status="synthetic")
            with self.assertRaises(RuntimeError):
                respond()
            args["demo"] = True
            self.assertEqual(respond(), data)
            data.update(source="live", status="available")
            with self.assertRaises(RuntimeError):
                respond()
