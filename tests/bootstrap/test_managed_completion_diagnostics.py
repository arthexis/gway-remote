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


@pytest.mark.parametrize("category", [
    "collector_host_proof", "collector_relay", "collector_forwarder_readiness",
    "collector_forwarder_service", "managed_completion_host_proof",
])
def test_local_collector_stage_never_reports_command_output(category):
    import subprocess
    from gway_remote.wireguard_satellite import CollectorStageError, _collector_checked

    def failed():
        raise subprocess.CalledProcessError(1, ["test"], stderr="private test marker")

    with pytest.raises(CollectorStageError) as caught:
        _collector_checked(category, failed)
    assert _bootstrap_failure_category("collector", caught.value) == category
    assert "private test marker" not in str(caught.value)
    assert caught.value.__suppress_context__


def test_collector_timeout_is_classified_at_local_stage():
    import subprocess
    from gway_remote.wireguard_satellite import CollectorStageError, _collector_checked

    def timed_out():
        raise subprocess.TimeoutExpired(["test"], 30)

    with pytest.raises(CollectorStageError) as caught:
        _collector_checked("collector_forwarder_readiness", timed_out)
    assert _bootstrap_failure_category("collector", caught.value) == "collector_forwarder_readiness"
