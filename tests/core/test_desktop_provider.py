import base64
import json
import struct
import unittest
from unittest.mock import patch

from gway_remote import desktop_capture as desktop
from gway_remote.mcp_tool_scope import required_scope


def png(width=960, height=540):
    # Trusted compositor format boundary: header and terminal IEND.
    return (desktop.PNG + b"\x00\x00\x00\x0dIHDR" + struct.pack(">II", width, height)
            + bytes(9) + b"\x00\x00\x00\x00IEND\xaeB\x60\x82")


class DesktopProviderTests(unittest.TestCase):
    def test_consent_fails_closed(self):
        for bad in ({}, {"expires_at": 100}, {"expires_at": 99}, {"expires_at": 1901},
                    {"expires_at": "200"}, {"expires_at": True},
                    {"expires_at": 200, "extra": 1}):
            with self.subTest(bad=bad), self.assertRaises(desktop.CaptureDenied):
                desktop.validate_consent(bad, 100)

    def test_consent_boundary(self):
        self.assertEqual(desktop.validate_consent({"expires_at": 1900}, 100), 1900)

    def test_declaration_execute_only_no_arguments(self):
        tool, = desktop.declarations()
        self.assertEqual(tool["name"], "capture")
        self.assertEqual(required_scope(tool), "execute")
        self.assertIs(tool["inputSchema"]["additionalProperties"], False)
        for args in ({"path": "/tmp/a.png"}, {"command": "grim"}, {"region": "any"}):
            with self.subTest(args=args), self.assertRaises(ValueError):
                desktop.dispatch("tools/call", {"name": "capture", "arguments": args})

    def test_no_consent_does_not_touch_compositor(self):
        with patch.object(desktop, "read_consent", side_effect=desktop.CaptureDenied("consent_absent")), \
                patch.object(desktop, "capture_png") as invoke:
            result = desktop.dispatch("tools/call", {"name": "capture", "arguments": {}})
            invoke.assert_not_called()
        self.assertTrue(result["isError"])
        self.assertEqual(json.loads(result["content"][0]["text"])["state"], "consent_absent")

    def test_capture_one_image_with_metadata_and_no_files(self):
        with patch.object(desktop, "read_consent", return_value=500), \
                patch.object(desktop, "compositor_env", return_value={"WAYLAND_DISPLAY": "wayland-0"}), \
                patch.object(desktop, "capture_png", return_value=png()) as invoke:
            result = desktop.capture()
            invoke.assert_called_once_with({"WAYLAND_DISPLAY": "wayland-0"})
        self.assertIs(result["isError"], False)
        self.assertEqual(json.loads(result["content"][0]["text"])["width"], 960)
        self.assertEqual(result["content"][1]["mimeType"], "image/png")
        self.assertEqual(base64.b64decode(result["content"][1]["data"]), png())
        self.assertLess(len(json.dumps(result)), 262144)

    def test_revocation_during_capture_discards_image(self):
        with patch.object(desktop, "read_consent", side_effect=[500, desktop.CaptureDenied("consent_absent")]), \
                patch.object(desktop, "compositor_env", return_value={}), \
                patch.object(desktop, "capture_png", return_value=png()):
            result = desktop.dispatch("tools/call", {"name": "capture", "arguments": {}})
        self.assertTrue(result["isError"])
        self.assertTrue(all(part["type"] != "image" for part in result["content"]))

    def test_png_validation(self):
        for index, data in enumerate((b"", b"not-png", png(0), png(4097), png()[:-1],
                                      bytes(desktop.MAX_PNG + 1))):
            with self.subTest(case=index), self.assertRaises(desktop.CaptureFailed):
                desktop.png_info(data)

    def test_transport_cap(self):
        self.assertLess(4 * ((desktop.MAX_PNG + 2) // 3) + 4096, 262144)
