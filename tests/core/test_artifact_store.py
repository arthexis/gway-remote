"""Hermetic storage and actual loopback gateway acceptance for private artifacts."""
import base64
import hashlib
import json
import os
from pathlib import Path
import struct
import tempfile
import threading
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import urlopen
import zlib

from gway_remote.artifact_store import ArtifactStore, CHUNK, MAX_IMAGE, png_manifest
from gway_remote.artifact_mcp import ArtifactAPI, ARTIFACT_NAMES, call_artifact
from gway_remote.desktop_artifact import run, maintain_spool
from gway_remote.desktop_capture import CaptureDenied
from gway_remote.mcp_bearer import BearerRegistry, BearerVerifier
from gway_remote.mcp_bearer_gateway import GatewayServer, effective_catalog, make_server
from gway_remote.mcp_principal_admission import owner_bound
from tests.helpers.mcp_http import bearer_post, mcp_call

OWNER = "1" * 24
OTHER = "2" * 24
RID = "3" * 32


def png(width=240, height=180):
    def block(kind, content):
        return struct.pack(">I", len(content)) + kind + content + struct.pack(">I", zlib.crc32(kind+content))
    rows = b"".join(b"\x00" + hashlib.shake_256(str(i).encode()).digest(width * 3)
                    for i in range(height))
    return (b"\x89PNG\r\n\x1a\n" + block(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
            + block(b"IDAT", zlib.compress(rows)) + block(b"IEND", b""))


class ArtifactStoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.now = 100
        self.store = ArtifactStore(Path(self.tmp.name) / "central", quota=MAX_IMAGE * 2,
                                   ttl=10, clock=lambda: self.now)
        self.data = png()

    def test_private_pending_transfer_and_hash(self):
        row, new = self.store.reserve(OWNER, RID)
        self.assertTrue(new)
        aid = row["artifact_id"]
        self.assertEqual(self.store.reserve(OWNER, RID), (row, False))
        for owner in (OWNER, OTHER):
            with self.assertRaises(LookupError):
                self.store.download(owner, aid)
        with self.assertRaises(LookupError):
            self.store.info(OTHER, aid)
        self.store.set_manifest(OWNER, aid, png_manifest(self.data))
        with self.assertRaises(ValueError):
            self.store.append(OWNER, aid, 1, b"x")
        for offset in range(0, len(self.data), CHUNK):
            result = self.store.append(OWNER, aid, offset, self.data[offset:offset+CHUNK])
        self.assertEqual(result["status"], "available")
        self.assertEqual(self.store.whole(OWNER, aid), self.data)
        self.assertEqual(self.store.list(OTHER), [])
        self.assertEqual(self.store.delete(OWNER, aid)["status"], "deleted")
        self.assertEqual(self.store.reserve(OWNER, RID)[0]["status"], "deleted")
        with self.assertRaises(LookupError):
            self.store.whole(OWNER, aid)

    def test_expiration_quota_and_no_replay(self):
        one, _ = self.store.reserve(OWNER, RID)
        self.store.reserve(OTHER, "4"*32)
        with self.assertRaises(RuntimeError):
            self.store.reserve(OWNER, "5"*32)
        self.now += 10
        with self.assertRaises(LookupError):
            self.store.info(OWNER, one["artifact_id"])
        self.assertEqual(self.store.list(OWNER), [])
        self.assertTrue(self.store.reserve(OWNER, "5"*32)[1])

    def test_idle_gateway_purge_removes_expired_disk_object(self):
        aid = self.store.reserve(OWNER, RID)[0]["artifact_id"]
        self.store.put(OWNER, aid, self.data)
        path = self.store.objects / (aid + ".png")
        self.assertTrue(path.is_file())
        self.now += 10
        from types import SimpleNamespace
        server = SimpleNamespace(artifact_api=SimpleNamespace(store=self.store))
        GatewayServer.service_actions(server)
        self.assertFalse(path.exists())
        with self.assertRaises(LookupError):
            self.store.info(OWNER, aid)

    def test_source_maintenance_uses_only_existing_spool(self):
        aid = self.store.reserve(OWNER, RID)[0]["artifact_id"]
        self.store.put(OWNER, aid, self.data)
        path = self.store.objects / (aid + ".png")
        missing = Path(self.tmp.name) / "absent"
        with patch("gway_remote.desktop_artifact.ROOT", missing):
            self.assertEqual(maintain_spool(), 0)
            self.assertFalse(missing.exists())
        with patch("gway_remote.desktop_artifact.ROOT", self.store.root):
            self.assertEqual(maintain_spool(), 1)
        self.assertFalse(path.exists())

    def test_corruption_never_publishes_and_reconcile(self):
        aid = self.store.reserve(OWNER, RID)[0]["artifact_id"]
        self.store.set_manifest(OWNER, aid, png_manifest(self.data))
        self.store.append(OWNER, aid, 0, self.data[:CHUNK])
        remainder = self.data[CHUNK:]
        with self.assertRaises(ValueError):
            self.store.append(OWNER, aid, CHUNK, b"x"+remainder[1:])
        self.assertEqual(self.store.info(OWNER, aid)["received"], CHUNK)
        with self.assertRaises(LookupError):
            self.store.download(OWNER, aid)
        self.assertEqual(self.store.append(OWNER, aid, CHUNK, remainder)["status"], "available")
        self.assertEqual(self.store.whole(OWNER, aid), self.data)

    def test_source_grant_required_and_rechecked(self):
        with patch("gway_remote.desktop_artifact.read_consent", side_effect=CaptureDenied("no")), \
                patch("gway_remote.desktop_artifact.capture_png") as capture:
            with self.assertRaises(CaptureDenied):
                run(self.store, OWNER, "stage", {"artifact_id": RID})
            capture.assert_not_called()
        with patch("gway_remote.desktop_artifact.read_consent", side_effect=[100, 100, 200]), \
                patch("gway_remote.desktop_artifact.compositor_env", return_value={}), \
                patch("gway_remote.desktop_artifact.capture_png", return_value=self.data) as capture:
            with self.assertRaises(CaptureDenied):
                run(self.store, OWNER, "stage", {"artifact_id": RID})
            capture.assert_called_once_with({}, scale=None, max_png=MAX_IMAGE)
        with self.assertRaises(LookupError):
            self.store.info(OWNER, RID)


class LoopbackArtifactTests(unittest.TestCase):
    def test_http_owner_scope_pending_resume_download_delete(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            central = ArtifactStore(root / "central")
            source = ArtifactStore(root / "source")
            registry = BearerRegistry(root / "tokens.sqlite")
            execute = registry.issue_combined(operator_approved=True)
            other = registry.issue_combined(operator_approved=True)
            read = registry.issue(scope="gway:read")
            owner_read = registry.issue(scope="gway:read", parent_id=execute.split("_")[1])
            verifier = BearerVerifier(registry.path)
            data = png()
            self.assertGreater(len(data), CHUNK)
            calls = []

            class Transport:
                def invoke_principal(self, node, request, *, trusted_scope, verified_principal):
                    calls.append((node, request["tool"], trusted_scope, verified_principal))
                    if request["tool"] == "stage":
                        with patch("gway_remote.desktop_artifact.read_consent", return_value=100), \
                                patch("gway_remote.desktop_artifact.compositor_env", return_value={}), \
                                patch("gway_remote.desktop_artifact.capture_png", return_value=data):
                            result = run(source, verified_principal, "stage", request["arguments"])
                        # Model lost response after the producer committed.
                        raise OSError("lost reply")
                    result = run(source, verified_principal, request["tool"], request["arguments"])
                    return {"content": [{"type": "text", "text": json.dumps(result)}], "isError": False}

            transport = Transport()
            api = ArtifactAPI(central, verifier, transport)
            self.assertTrue(owner_bound("desktop_artifact"))
            tools, projection = effective_catalog([], artifact_api=api)
            self.assertTrue(ARTIFACT_NAMES.issubset({t["name"] for t in tools}))
            self.assertEqual(next(x["required_scope"] for x in projection["tools"] if x["name"] == "artifact__delete"), "gway:execute")
            with make_server(("127.0.0.1", 0), verifier, "http://127.0.0.1:1/mcp",
                             "test-only", artifact_api=api) as gateway:
                t = threading.Thread(target=gateway.serve_forever, daemon=True)
                t.start()
                self.addCleanup(t.join, 5)
                self.addCleanup(gateway.shutdown)
                url = "http://127.0.0.1:%d/mcp" % gateway.server_port

                def call(name, args, token=execute):
                    with urlopen(bearer_post(url, mcp_call(name, args), token), timeout=5) as response:
                        return json.loads(json.load(response)["result"]["content"][0]["text"])

                args = {"node": "gway-001", "request_id": RID}
                with self.assertRaises(HTTPError) as denied:
                    call("desktop__capture", args, read)
                self.assertEqual(denied.exception.code, 401)
                denied.exception.close()
                self.assertEqual(calls, [])
                pending = call("desktop__capture", args)
                aid = pending["artifact_id"]
                self.assertEqual(pending["transfer_state"], "stage_unconfirmed")
                self.assertEqual(call("desktop__capture", args)["artifact_id"], aid)
                self.assertEqual(sum(x[1] == "stage" for x in calls), 1)
                params = {"artifact_id": aid}
                self.assertEqual(call("artifact__info", params, other), {"error": "not_found"})
                self.assertEqual(call("artifact__download", params), {"error": "not_found"})
                for _ in range(4):
                    result = call("artifact__collect", params)
                    if result["status"] == "available":
                        break
                self.assertEqual(result["status"], "available")
                self.assertEqual(result["sha256"], hashlib.sha256(data).hexdigest())
                offset = 0
                received = b""
                while offset is not None:
                    chunk = call("artifact__download", {**params, "offset": offset})
                    received += base64.b64decode(chunk["data"], validate=True)
                    offset = chunk["next_offset"]
                self.assertEqual(received, data)
                self.assertEqual(call("artifact__list", {}, other), {"items": []})
                self.assertEqual(call("artifact__info", params, owner_read)["sha256"], hashlib.sha256(data).hexdigest())
                with self.assertRaises(HTTPError) as denied:
                    call("artifact__delete", params, owner_read)
                self.assertEqual(denied.exception.code, 401)
                denied.exception.close()
                with urlopen(bearer_post(url, mcp_call("artifact__preview", params), owner_read), timeout=5) as response:
                    preview = json.load(response)["result"]["content"][0]
                self.assertEqual(preview["mimeType"], "image/jpeg")
                self.assertTrue(base64.b64decode(preview["data"], validate=True).startswith(b"\xff\xd8"))
                self.assertEqual(call("artifact__delete", params)["status"], "deleted")
                self.assertEqual(call("artifact__download", params), {"error": "not_found"})
                self.assertEqual(call("desktop__capture", args)["status"], "deleted")
                gateway.shutdown()
