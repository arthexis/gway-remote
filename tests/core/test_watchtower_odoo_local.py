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

