"""Pinned file and registration contracts for both policy versions."""
import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from gway_remote.mcp_source_policy import load_source_policy

PATH = "/etc/gway-mcp-gateway/sources.json"


def registration(name="reports", **changes):
    return {
        "source_id": name, "revision": "a" * 40, "executable": "/opt/mcp/bin/server",
        "argv": ["/opt/mcp/bin/server"], "run_as": "mcpsvc", "enabled": True, **changes,
    }


class SourcePolicyTests(unittest.TestCase):
    def load(self, *sources, version=2, wrong_digest=False):
        raw = json.dumps({"version": version, "sources": sources}).encode()
        digest = "0" * 64 if wrong_digest else hashlib.sha256(raw).hexdigest()
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "sources.json"
            path.write_bytes(raw)
            path.chmod(0o600)
            # Redirect only this file and simulate root ownership without
            # replacing Path.stat globally or bypassing the digest check.
            file = Mock(wraps=path)
            file.stat.return_value = SimpleNamespace(st_uid=0, st_mode=path.stat().st_mode)
            with patch("gway_remote.mcp_source_policy.Path", return_value=file):
                return load_source_policy(PATH, expected_sha256=digest)

    def test_protected_location_and_digest(self):
        with self.assertRaisesRegex(ValueError, "protected"):
            load_source_policy("/tmp/sources.json", expected_sha256="a" * 64)
        with self.assertRaisesRegex(ValueError, "checksum"):
            load_source_policy(PATH, expected_sha256="main")
        with self.assertRaisesRegex(ValueError, "digest mismatch"):
            self.load(wrong_digest=True)

    def test_v2_dynamic_catalog_with_and_without_legacy_marker(self):
        for options in ({}, {"permission": "read"}):
            with self.subTest(options=options):
                registrations, catalogs = self.load(
                    {"registration": registration(**options)},
                    {"registration": registration("inventory", **options)},
                    {"registration": registration("disabled", enabled=False, **options)})
                self.assertEqual([r.source_id for r in registrations], ["reports", "inventory", "disabled"])
                self.assertFalse(registrations[-1].enabled)
                self.assertEqual(catalogs, {"reports": [], "inventory": []})

    def test_v1_requires_explicit_catalog(self):
        item = {"registration": registration(permission="read")}
        registrations, catalogs = self.load({**item, "tools": []}, version=1)
        self.assertEqual(registrations[0].source_id, "reports")
        self.assertEqual(catalogs, {"reports": []})
        with self.assertRaises(ValueError):
            self.load(item, version=1)

    def test_v2_rejects_static_catalog(self):
        for options in ({}, {"permission": "read"}):
            with self.subTest(options=options), self.assertRaises(ValueError):
                self.load({"registration": registration(**options), "tools": []})

    def test_duplicate_ids_include_disabled_sources(self):
        for first in (False, True):
            for second in (False, True):
                with self.subTest(first=first, second=second), self.assertRaisesRegex(ValueError, "duplicate"):
                    self.load({"registration": registration(enabled=first, permission="read")},
                              {"registration": registration(enabled=second)})

    def test_invalid_registration_fields(self):
        for changes in ({"permission": "execute"}, {"argv": {"/opt/mcp/bin/server": 1}},
                        {"argv": None}, {"unknown": True}):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                self.load({"registration": registration(**changes)})
