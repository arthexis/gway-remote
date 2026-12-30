"""Keep the default local pytest run distinct from complete CI coverage."""
import pytest
from tests.support.integration_mode import full_integration_enabled


def pytest_configure(config):
    config.addinivalue_line("markers", "ci_integration: requires the supported integration test environment")


@pytest.hookimpl(tryfirst=True)
def pytest_collection_modifyitems(config, items):
    integration = []
    for item in items:
        if getattr(getattr(item, "obj", None), "__gway_ci_integration__", False):
            item.add_marker("ci_integration")
            integration.append(item)
    if integration and not full_integration_enabled():
        excluded = set(integration)
        items[:] = [item for item in items if item not in excluded]
        config.hook.pytest_deselected(items=integration)
        config._gway_local_integration_excluded = len(integration)


def pytest_terminal_summary(terminalreporter, config):
    count = getattr(config, "_gway_local_integration_excluded", 0)
    if count:
        terminalreporter.write_line(
            f"LOCAL SUITE ONLY: {count} CI integration cases excluded; "
            "complete coverage requires the supported CI environment.", yellow=True
        )
