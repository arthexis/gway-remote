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

    def test_existing_provider_constraints_preserved(self):
        row = copy.deepcopy(MANIFEST)
        schema = {"type": "object", "properties": {
            "id": {"type": "integer", "minimum": 1, "maximum": 10**18},
            "seconds": {"type": "integer", "minimum": 1, "maximum": 300, "default": 10},
            "sections": {"type": "array", "items": {"type": "string"}, "uniqueItems": True},
            "request": {"type": "string", "format": "uuid"},
            "digest": {"type": "string", "pattern": "^[0-9a-f]{64}$"},
            "repo": {"type": "string", "pattern": r"^arthexis/(?!\.{1,2}$)[A-Za-z0-9_.-]{1,100}$"},
        }}
        row["tools"][0]["inputSchema"] = schema
        result = validate(json.dumps(row).encode())
        self.assertFalse(result["registered"])
        before = result["manifest_sha256"]
        schema["properties"]["id"]["maximum"] -= 1
        self.assertNotEqual(validate(json.dumps(row).encode())["manifest_sha256"], before)

    def test_rejects_malformed_constraints(self):
        for constraint in [
            {"type": "integer", "minimum": True},
            {"type": "integer", "maximum": 1.5},
            {"type": "integer", "maximum": 2**63},
            {"type": "integer", "minimum": 2, "maximum": 1},
            {"type": "string", "minimum": 1},
            {"type": "string", "pattern": "(a+)+"},
            {"type": "string", "format": "uri"},
            {"type": "array", "uniqueItems": 1},
            {"type": "integer", "uniqueItems": True},
        ]:
            row = copy.deepcopy(MANIFEST)
            row["tools"][0]["inputSchema"]["properties"]["x"] = constraint
            with self.subTest(constraint=constraint), self.assertRaises(ValueError):
                validate(json.dumps(row).encode())

    def test_reviewed_string_map_declaration_only(self):
        row = copy.deepcopy(MANIFEST)
        props = row["tools"][0]["inputSchema"]["properties"]
        props["inputs"] = {"type": "object", "additionalProperties": {"type": "string"}}
        result = validate(json.dumps(row).encode())
        self.assertFalse(result["registered"])
        self.assertEqual(result["artifact_verification"], "not_checked")
        for rule in [
            {"type": "object", "additionalProperties": {"type": "object"}},
            {"type": "object", "additionalProperties": {"type": "string", "pattern": "."}},
            {"type": "object", "properties": {"x": {"type": "string"}},
             "additionalProperties": {"type": "string"}},
        ]:
            props["inputs"] = rule
            with self.subTest(rule=rule), self.assertRaises(ValueError):
                validate(json.dumps(row).encode())

    def test_exact_bounded_cursor_and_key_patterns(self):
        row = copy.deepcopy(MANIFEST)
        props = row["tools"][0]["inputSchema"]["properties"]
        for rule in [
            {"type": "string", "pattern": "^[0-9a-f]{32}$"},
            {"type": "string", "pattern": r"^v1\.[0-9a-f]{16}\.[0-9a-f]{32}$"},
            {"type": "string", "pattern": "^[A-Za-z0-9_-]+$", "minLength": 1, "maxLength": 768},
        ]:
            props["cursor"] = rule
            self.assertFalse(validate(json.dumps(row).encode())["registered"])
        for rule in [
            {"type": "string", "pattern": "^[A-Za-z0-9_-]+$"},
            {"type": "string", "pattern": "^[A-Za-z0-9_-]+$", "minLength": 0, "maxLength": 768},
            {"type": "string", "pattern": "^[A-Za-z0-9_-]+$", "minLength": 1, "maxLength": 769},
            {"type": "string", "pattern": "^[0-9a-f]+$"},
        ]:
            props["cursor"] = rule
            with self.subTest(rule=rule), self.assertRaises(ValueError):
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
