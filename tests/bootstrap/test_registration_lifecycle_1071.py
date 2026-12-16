"""Registration lifecycle overview tests; use a disposable enrollment ledger."""
import pytest

from gway_remote.registration_status import render_status
from gway_remote.watchtower_enrollment_ledger import FreshDeviceRequired


ORIGIN = "https://register.gelectriic.com"


def test_overview_distinguishes_live_and_historical_sessions(ledger):
    first = ledger.register("gway-003", public_url=ORIGIN)
    other = ledger.register("gway-006", public_url=ORIGIN)
    latest = ledger.register("gway-003", public_url=ORIGIN)
    assert len(ledger.bootstrap_status()) == 3
    assert len(ledger.bootstrap_status("gway-003", all_rows=True)) == 2
    rows = ledger.registration_status("gway-003")
    assert len(rows) == 1
    assert rows[0]["bootstrap"] == "available"
    assert rows[0]["enrollment"] == "absent"
    assert rows[0]["historical_count"] == 1
    assert rows[0]["reachability"] == rows[0]["execution_eligibility"] == "unknown"
    rendered = render_status(rows)
    assert "gway-003" in rendered and "gway-006" not in rendered
    for receipt in (first, other, latest):
        assert receipt["url"] not in rendered
        assert receipt["id"] not in rendered
        assert receipt["url"] not in str(rows)
    ledger.revoke_bootstrap(latest["id"])
    assert ledger.registration_status("gway-003")[0]["bootstrap"] == "revoked"
    assert ledger.registration_status("gway-006")[0]["bootstrap"] == "available"


def test_unknown_node_and_invalid_filter(ledger):
    assert ledger.registration_status("gway-003")[0]["bootstrap"] == "absent"
    assert ledger.registration_status() == []
    assert ledger.bootstrap_status("gway-003") == []
    with pytest.raises(ValueError):
        ledger.registration_status("../invalid")


def test_fresh_profile_does_not_override_existing_enrollment(ledger):
    issued = ledger.register("gway-003", public_url=ORIGIN)
    ledger.reserve(device="gway-003", public_key="A" * 43 + "=",
                   token=issued["url"].rsplit("/", 1)[-1], occupied=[])
    with pytest.raises(FreshDeviceRequired):
        ledger.register("gway-003", public_url=ORIGIN, profile="ocpp-satellite-v3")
    assert ledger.registration_status("gway-003")[0]["enrollment"] == "pending"
