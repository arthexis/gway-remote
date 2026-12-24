from pathlib import Path
import unittest
from unittest.mock import patch
from gway_remote import watchtower_odoo_local as local


class RoutingTests(unittest.TestCase):
    def test_only_implicit_bounded_opportunity_search_is_local(self):
        self.assertTrue(local.can_read(local.NAME, {"limit": 3}))
        for name, query in (("odoo__crm_opportunity_create", {}),
                            (local.NAME, {"node": "gway-001", "limit": 3}),
                            (local.NAME, {"node": "watchtower"}),
                            (local.NAME, {"limit": 21}),
                            (local.NAME, {"scope": "execute"}),
                            (local.NAME, {"query": "a\nb"})):
            self.assertFalse(local.can_read(name, query))

    def test_only_pre_dispatch_absence_allows_existing_odoo_path(self):
        with patch.object(local, "call", side_effect=local.NotDispatched) as call:
            self.assertIsNone(local.local_result(local.NAME, {"limit": 3}, {}))
            call.assert_not_called()
            self.assertIsNone(local.local_result(local.NAME, {"limit": 3},
                                                 {"GWAY_ODOO_WATCHTOWER_LOCAL_READ": "1"}))
        with patch.object(local, "call", side_effect=TimeoutError):
            with self.assertRaises(TimeoutError):
                local.local_result(local.NAME, {"limit": 3}, {"GWAY_ODOO_WATCHTOWER_LOCAL_READ": "1"})

    def test_refuse_foreign_file_at_socket_path(self):
        with self.assertRaises(PermissionError):
            local.call({"limit": 3}, Path(__file__))

    def test_second_tier_admits_only_bounded_hostless_crm_reads(self):
        for key, args in ((local.DETAIL, {"id": 1}), ("odoo__crm_stage_list", {"limit": 2}),
                          ("odoo__crm_team_list", {})):
            with self.subTest(key=key):
                self.assertTrue(local.can_read(key, args))
                self.assertFalse(local.can_read(key, {**args, "node": "gway-001"}))
                with patch.object(local, "call", return_value={"content": []}) as call:
                    self.assertIsNone(local.local_result(key, args, {"GWAY_ODOO_WATCHTOWER_LOCAL_READ": "1"}))
                    call.assert_not_called()
                    self.assertEqual(local.local_result(key, args, {"GWAY_ODOO_WATCHTOWER_LOCAL_READ": "1",
                                                                      "GWAY_ODOO_WATCHTOWER_CRM_READS": "1"}),
                                     {"content": []})
                    call.assert_called_once_with(args, name=key)
        for key, args in ((local.DETAIL, {"id": True}), ("odoo__crm_team_list", {"limit": 21}),
                          ("odoo__crm_stage_list", {"offset": 201}), ("odoo__crm_receipt_status", {}),
                          ("odoo__crm_opportunity_stage_move", {})):
            self.assertFalse(local.can_read(key, args))

    def test_vehicle_reads_are_independently_gated(self):
        scoped = {"GWAY_ODOO_WATCHTOWER_LOCAL_READ": "1", "GWAY_ODOO_WATCHTOWER_CRM_READS": "1"}
        request = {"query": "ZZZ", "field": "vin"}
        for name, args in ((local.VEHICLE_GET, {"id": 1}), (local.VEHICLE_SEARCH, request)):
            self.assertTrue(local.can_read(name, args))
            self.assertFalse(local.can_read(name, {**args, "node": "gway-001"}))
            with patch("gway_remote.mcp_principal_admission.owner_bound", return_value=True):
                self.assertFalse(local.can_read(name, args))
            with patch.object(local, "call", return_value={"content": []}) as call:
                self.assertIsNone(local.local_result(name, args, scoped))
                call.assert_not_called()
                self.assertEqual(local.local_result(name, args,
                                 {**scoped, "GWAY_ODOO_WATCHTOWER_VEHICLE_READS": "1"}), {"content": []})
                call.assert_called_once_with(args, name=name)
        for name, args in ((local.VEHICLE_GET, {"id": True}), (local.VEHICLE_GET, {"id": 1, "operation": "write"}),
                          (local.VEHICLE_SEARCH, {**request, "limit": 21}),
                          (local.VEHICLE_SEARCH, {**request, "field": "name"}),
                          (local.VEHICLE_SEARCH, {**request, "query": "a\nb"}),
                          ("odoo__vehicle_update", {"id": 1})):
            self.assertFalse(local.can_read(name, args))

    def test_quote_search_requires_staged_flag_bounds_and_hostless_scope(self):
        name, args = local.QUOTE_SEARCH, {"query": "fixture"}
        self.assertTrue(local.can_read(name, args))
        for override in ({"node": "gway-001"}, {"query": "   "}, {"limit": True},
                         {"limit": 21}, {"query": "x\ny"}, {"offset": 1}):
            self.assertFalse(local.can_read(name, {**args, **override}))
        self.assertFalse(local.can_read("odoo__quotation_get", {"id": 1}))
        with patch("gway_remote.mcp_principal_admission.owner_bound", return_value=True):
            self.assertFalse(local.can_read(name, args))
        flags = {"GWAY_ODOO_WATCHTOWER_LOCAL_READ": "1"}
        with patch.object(local, "call", return_value={"content": []}) as call:
            self.assertIsNone(local.local_result(name, args, flags))
            call.assert_not_called()
            self.assertEqual(local.local_result(name, args,
                             {**flags, "GWAY_ODOO_WATCHTOWER_QUOTE_SEARCH": "1"}), {"content": []})
            call.assert_called_once_with(args, name=name)

    def test_manuales_reads_are_bounded_and_independently_gated(self):
        for key, args in ((local.BLOG_GET, {"id": 2}), (local.BLOG_SEARCH, {"query": "fixture"})):
            self.assertTrue(local.can_read(key, args))
            self.assertFalse(local.can_read(key, {**args, "node": "gway-001"}))
            self.assertFalse(local.can_read(key, {**args, "blog_id": 3}))
            with patch("gway_remote.mcp_principal_admission.owner_bound", return_value=True):
                self.assertFalse(local.can_read(key, args))
            flags = {"GWAY_ODOO_WATCHTOWER_LOCAL_READ": "1", "GWAY_ODOO_WATCHTOWER_QUOTE_SEARCH": "1"}
            with patch.object(local, "call", return_value={"content": []}) as call:
                self.assertIsNone(local.local_result(key, args, flags))
                call.assert_not_called()
                self.assertEqual(local.local_result(key, args, {**flags, "GWAY_ODOO_WATCHTOWER_BLOG_READS": "1"}),
                                 {"content": []})
                call.assert_called_once_with(args, name=key)
        self.assertFalse(local.can_read(local.BLOG_GET, {"id": True}))
        self.assertFalse(local.can_read(local.BLOG_SEARCH, {"query": "p", "limit": 21}))
        self.assertFalse(local.can_read("odoo__blog_post_create", {"id": 1}))

    def test_only_bounded_unpriced_hostless_previews_are_admitted(self):
        manifest = {"template_id": 1, "customer": {"name": "Fixture"}}
        args = {"manifest": manifest}
        self.assertTrue(local.can_read(local.PREVIEW, args))
        self.assertFalse(local.can_read(local.PREVIEW, {**args, "node": "gway-001"}))
        for change in ({"labor_pricing": {}}, {"expected_plan": "fixture"},
                       {"apply": True}, {"template_id": True},
                       {"edits": [{"name": "z" * 5000}]}):
            self.assertFalse(local.can_read(local.PREVIEW, {"manifest": {**manifest, **change}}))
        self.assertFalse(local.can_read("odoo__quotation_create", args))
        with patch("gway_remote.mcp_principal_admission.owner_bound", return_value=True):
            self.assertFalse(local.can_read(local.PREVIEW, args))
        flags = {"GWAY_ODOO_WATCHTOWER_LOCAL_READ": "1"}
        with patch.object(local, "call", return_value={"content": []}) as call:
            self.assertIsNone(local.local_result(local.PREVIEW, args, flags))
            call.assert_not_called()
            local.local_result(local.PREVIEW, args, {**flags, "GWAY_ODOO_WATCHTOWER_PREVIEW": "1"})
            call.assert_called_once_with(args, name=local.PREVIEW)
