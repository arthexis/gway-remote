"""Catalog observations must not affect authorization or disclose client values."""

import hashlib
import unittest

from gway_remote.mcp_catalog_diagnostics import comparison, validate_inspection


class CatalogDiagnosticsTests(unittest.TestCase):
    tools = [{"name": "node_exec", "inputSchema": {"type": "object", "properties": {}}},
             {"name": "node_inspect"}]

    def test_legacy_projection_unchanged(self):
        validate_inspection({})
        self.assertEqual(comparison(self.tools, {}), {})

    def test_order_independent_names_do_not_assert_schema_parity(self):
        args = {"client_tools": ["node_inspect", "node_exec"]}
        validate_inspection(args)
        report = comparison(self.tools, args)["client_comparison"]
        self.assertTrue(report["names_match"])
        self.assertEqual(report["actions"], [])

    def test_differences_are_directional_and_never_echo_client_only_values(self):
        args = {"client_tools": ["private", "node_exec"], "schema_tools": ["private"]}
        result = comparison(self.tools, args)
        self.assertNotIn("private", str(result))
        self.assertEqual(result["unlisted_schema_count"], 1)
        report = result["client_comparison"]
        self.assertEqual(report["missing_on_client"], ["node_inspect"])
        self.assertEqual(report["client_only_count"], 1)
        self.assertEqual(len(report["actions"]), 2)
        self.assertFalse(report["names_match"])

    def test_empty_snapshot_is_distinct_from_omission_and_bounded(self):
        tools = [{"name": str(i)} for i in range(40)]
        report = comparison(tools, {"client_tools": []})["client_comparison"]
        self.assertEqual(len(report["missing_on_client"]), 32)
        self.assertEqual(report["missing_on_client_count"], 40)

    def test_fingerprint_uses_sorted_keys_and_preserves_unknown(self):
        args = {"schema_tools": ["node_exec", "node_inspect"]}
        result = comparison(self.tools, args)["input_schema_sha256"]
        expected = hashlib.sha256(b'{"properties":{},"type":"object"}').hexdigest()
        self.assertEqual(result, {"node_exec": expected, "node_inspect": None})
        changed = [{"name": "node_exec", "inputSchema": {"type": "string"}}]
        self.assertNotEqual(comparison(changed, args)["input_schema_sha256"]["node_exec"], expected)

    def test_strict_request_boundary(self):
        for bad in (None, [], {"node": "other"}, {"client_tools": "text"},
                    {"client_tools": ["a", "a"]}, {"schema_tools": [None]},
                    {"schema_tools": ["bad name"]}, {"client_tools": ["x" * 129]},
                    {"client_tools": [str(i) for i in range(513)]},
                    {"schema_tools": [str(i) for i in range(17)]}):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                validate_inspection(bad)
