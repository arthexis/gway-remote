"""The local test selection must never silently exclude CI coverage."""
import os
import unittest
from unittest.mock import patch
from tests.support.integration_mode import ci_integration, full_integration_enabled


class IntegrationModeTests(unittest.TestCase):
    def test_local_mode_marks_and_skips_for_legacy_unittest(self):
        with patch.dict(os.environ, {}, clear=True):
            self.assertFalse(full_integration_enabled())
            @ci_integration
            def case():
                self.fail("local integration case executed")
            self.assertTrue(case.__gway_ci_integration__)
            self.assertTrue(case.__unittest_skip__)
            with self.assertRaises(unittest.SkipTest):
                case()

    def test_ci_and_explicit_full_mode_run_the_marked_case(self):
        for env in ({"GWAY_FULL_TESTS": "1"}, {"GITHUB_ACTIONS": "true"}):
            with self.subTest(env=env), patch.dict(os.environ, env, clear=True):
                self.assertTrue(full_integration_enabled())
                @ci_integration
                def case():
                    return "ran"
                self.assertTrue(case.__gway_ci_integration__)
                self.assertFalse(getattr(case, "__unittest_skip__", False))
                self.assertEqual(case(), "ran")
