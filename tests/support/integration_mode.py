"""Explicit CI integration cases, separate from the normal local suite."""
import os
import unittest


def full_integration_enabled():
    return os.environ.get("GWAY_FULL_TESTS") == "1" or os.environ.get("GITHUB_ACTIONS") == "true"


def ci_integration(test):
    """Mark an integration case without adding a pytest dependency to unittest."""
    if not full_integration_enabled():
        test = unittest.skip("CI integration; set GWAY_FULL_TESTS=1 in a capable test environment")(test)
    test.__gway_ci_integration__ = True
    return test
