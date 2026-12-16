from urllib.error import HTTPError, URLError

import pytest

from gway_remote.wireguard_satellite import _bootstrap_failure_category


@pytest.mark.parametrize("status, category", [
    (400, "managed_completion_invalid_request"),
    (403, "managed_completion_rejected"),
    (404, "managed_completion_unavailable"),
    (500, "managed_completion_http_error"),
])
def test_completion_http_failure_is_not_reported_as_collector_failure(status, category):
    error = HTTPError("https://example.invalid/private", status, "private", {}, None)
    assert _bootstrap_failure_category("managed_completion", error) == category
    assert _bootstrap_failure_category("collector", error) == {
        403: "collector_rejected", 404: "collector_session_unavailable",
    }.get(status, "collector_http_error")


def test_completion_transport_failure_is_distinct():
    assert _bootstrap_failure_category("managed_completion", URLError("private")) == "managed_completion_transport"
    assert _bootstrap_failure_category("managed_completion", TimeoutError("private")) == "managed_completion_transport"
