import base64
import json
import struct
from unittest.mock import patch

import pytest

from gway_remote import desktop_capture as desktop
from gway_remote.mcp_tool_scope import required_scope


def png(width=960, height=540):
    # Trusted compositor format boundary: header and terminal IEND.
    return (desktop.PNG + b"\x00\x00\x00\x0dIHDR" + struct.pack(">II", width, height)
            + bytes(9) + b"\x00\x00\x00\x00IEND\xaeB\x60\x82")


@pytest.mark.parametrize("bad", [
    {}, {"expires_at": 100}, {"expires_at": 99}, {"expires_at": 1901},
    {"expires_at": "200"}, {"expires_at": True}, {"expires_at": 200, "extra": 1},
])
def test_consent_fails_closed(bad):
    with pytest.raises(desktop.CaptureDenied):
        desktop.validate_consent(bad, 100)


def test_consent_boundary():
    assert desktop.validate_consent({"expires_at": 1900}, 100) == 1900


def test_declaration_execute_only_no_arguments():
    tool, = desktop.declarations()
    assert tool["name"] == "capture"
    assert required_scope(tool) == "execute"
    assert tool["inputSchema"]["additionalProperties"] is False
    for args in ({"path": "/tmp/a.png"}, {"command": "grim"}, {"region": "any"}):
        with pytest.raises(ValueError):
            desktop.dispatch("tools/call", {"name": "capture", "arguments": args})


def test_no_consent_does_not_touch_compositor():
    with patch.object(desktop, "read_consent", side_effect=desktop.CaptureDenied("consent_absent")), \
            patch.object(desktop, "capture_png") as invoke:
        result = desktop.dispatch("tools/call", {"name": "capture", "arguments": {}})
        invoke.assert_not_called()
    assert result["isError"]
    assert json.loads(result["content"][0]["text"])["state"] == "consent_absent"


def test_capture_one_image_with_metadata_and_no_files():
    with patch.object(desktop, "read_consent", return_value=500), \
            patch.object(desktop, "compositor_env", return_value={"WAYLAND_DISPLAY": "wayland-0"}), \
            patch.object(desktop, "capture_png", return_value=png()) as invoke:
        result = desktop.capture()
        invoke.assert_called_once_with({"WAYLAND_DISPLAY": "wayland-0"})
    assert result["isError"] is False
    assert json.loads(result["content"][0]["text"])["width"] == 960
    assert result["content"][1]["mimeType"] == "image/png"
    assert base64.b64decode(result["content"][1]["data"]) == png()
    assert len(json.dumps(result)) < 262144


def test_revocation_during_capture_discards_image():
    with patch.object(desktop, "read_consent", side_effect=[500, desktop.CaptureDenied("consent_absent")]), \
            patch.object(desktop, "compositor_env", return_value={}), \
            patch.object(desktop, "capture_png", return_value=png()):
        result = desktop.dispatch("tools/call", {"name": "capture", "arguments": {}})
    assert result["isError"]
    assert all(part["type"] != "image" for part in result["content"])


@pytest.mark.parametrize("data", [b"", b"not-png", png(0), png(4097), png()[:-1],
                                  bytes(desktop.MAX_PNG + 1)])
def test_png_validation(data):
    with pytest.raises(desktop.CaptureFailed):
        desktop.png_info(data)


def test_transport_cap():
    assert 4 * ((desktop.MAX_PNG + 2) // 3) + 4096 < 262144
