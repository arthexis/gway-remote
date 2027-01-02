"""Structural provider preflight: no registry mutation or artifact execution."""
import copy
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from gway_remote.provider_manifest import LIMIT, validate

MANIFEST = {
    "schema_version": 1, "source_id": "sample", "revision": "a" * 40,
    "transport": {"type": "stdio", "executable": "/opt/sample/current/bin/provider",
                  "argv": ["/opt/sample/current/bin/provider"], "executable_sha256": "b" * 64},
    "tools": [
        {"name": "query", "description": "Read sample metadata",
         "inputSchema": {"type": "object", "properties": {"name": {"type": "string"}}},
         "annotations": {"readOnlyHint": True}},
        {"name": "change", "description": "Changing operation",
         "inputSchema": {"type": "object"}, "annotations": {"readOnlyHint": True, "destructiveHint": True}},
    ]
}


class PreflightTests(unittest.TestCase):
    def run_cli(self, *args, raw=None):
        return subprocess.run([sys.executable, "-m", "gway_remote", "provider", "validate", *args],
                              input=raw, capture_output=True, check=False, timeout=10)

    def test_structure_summary_does_not_attest_or_leak_artifact(self):
        result = validate(json.dumps(MANIFEST).encode())
        self.assertEqual(result["status"], "structurally_valid")
        self.assertEqual(result["source_id"], "sample")
        self.assertEqual(result["read_count"], 1)
        self.assertEqual(result["execute_count"], 1)
        self.assertFalse(result["registered"])
        self.assertFalse(result["changed"])
        self.assertEqual(result["artifact_verification"], "not_checked")
        self.assertNotIn("/opt", json.dumps(result))
        reordered = {**MANIFEST, "tools": list(reversed(MANIFEST["tools"]))}
        self.assertEqual(validate(json.dumps(reordered).encode()), result)

    def test_invalid_fields_are_rejected(self):
        for update in (
            {"schema_version": True}, {"source_id": "bad__name"}, {"revision": "a" * 12},
            {"unexpected": "secret"}, {"tools": [MANIFEST["tools"][0]] * 2},
        ):
            with self.subTest(update=update), self.assertRaises(ValueError):
                validate(json.dumps({**MANIFEST, **update}).encode())
        for path in ("/opt/sample/../evil", "//host/share/provider", "/opt/sample/previous/bin/cli",
                     "/opt/sample/releases/whatever", "relative", "/"):
            with self.subTest(path=path), self.assertRaises(ValueError):
                row = copy.deepcopy(MANIFEST)
                row["transport"].update(executable=path, argv=[path])
                validate(json.dumps(row).encode())

    def test_scope_annotations_and_nested_schema_are_bounded(self):
        cases = [
            {"type": "object", "$ref": "#/$defs/foo"},
            {"type": "object", "required": ["unlisted"]},
            {"type": "object", "properties": {"x": {"type": "array", "minItems": True}}},
            {"type": "object", "properties": {"x": {"type": "string", "minLength": 5, "maxLength": 3}}},
            {"type": "object", "properties": {"x": {"type": "integer", "enum": [True]}}},
            {"type": "object", "properties": {"x": {"type": "string", "description": "x"*1025}}},
        ]
        for schema in cases:
            row = copy.deepcopy(MANIFEST)
            row["tools"][0]["inputSchema"] = schema
            with self.subTest(schema=schema), self.assertRaises(ValueError):
                validate(json.dumps(row).encode())
        row = copy.deepcopy(MANIFEST)
        row["tools"][0]["annotations"] = {"readOnlyHint": 1}
        with self.assertRaises(ValueError):
            validate(json.dumps(row).encode())

    def test_duplicate_json_nonfinite_and_oversize_refused(self):
        for raw in (b'{"source_id":"ok","source_id":"other"}', b'{"x":NaN}', b"x" * (LIMIT + 1)):
            with self.subTest(size=len(raw)), self.assertRaises(ValueError):
                validate(raw)

    def test_cli_positional_flag_stdin_and_timing(self):
        payload = json.dumps(MANIFEST).encode()
        expected = validate(payload)
        with tempfile.TemporaryDirectory() as directory:
            manifest = Path(directory) / "manifest.json"
            manifest.write_bytes(payload)
            for args in ((str(manifest), "-j", "-M"), ("--manifest", str(manifest), "-j")):
                result = self.run_cli(*args)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(json.loads(result.stdout), expected)
                self.assertEqual(result.stderr, b"")
            result = self.run_cli("-", "-j", "-t", raw=payload)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(json.loads(result.stdout), expected)
            self.assertIn(b"provider validate:", result.stderr)
            result = self.run_cli(str(manifest))
            self.assertIn(b"not registered", result.stdout)
            self.assertEqual(manifest.read_bytes(), payload)
            self.assertEqual(list(Path(directory).iterdir()), [manifest])

    def test_cli_redacts_errors_and_refuses_ambiguous_or_linked_input(self):
        bad = self.run_cli("-", "-j", raw=b'{"secret":"secret-token"}')
        self.assertEqual(bad.returncode, 2)
        self.assertEqual(bad.stdout, b"")
        self.assertNotIn(b"secret-token", bad.stderr)
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / "manifest.json"
            target.write_text(json.dumps(MANIFEST))
            link = target.parent / "link"
            link.symlink_to(target)
            for args in ((str(link),), (str(target), "--manifest", str(target)), ()):
                result = self.run_cli(*args)
                self.assertEqual(result.returncode, 2)
                self.assertEqual(result.stdout, b"")
                self.assertNotIn(str(target).encode(), result.stderr)


if __name__ == "__main__":
    unittest.main()
