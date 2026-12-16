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

def test_renew_preserves_exact_profile_and_is_scoped(ledger):
    first = ledger.register("gway-003", public_url=ORIGIN, profile="ocpp-satellite-v3")
    other = ledger.register("gway-006", public_url=ORIGIN)
    following = ledger.renew_bootstrap("gway-003", minutes=30, public_url=ORIGIN)
    assert first["id"] != following["id"]
    assert ledger.bootstrap_session(following["url"].rsplit("/", 1)[-1])["profile"] == "ocpp-satellite-v3"
    assert ledger.revoke_node_bootstraps("gway-003") == 1
    assert ledger.revoke_node_bootstraps("gway-003") == 0
    assert ledger.bootstrap_session(other["url"].rsplit("/", 1)[-1])["device"] == "gway-006"
    with pytest.raises(ValueError, match="no renewable"):
        ledger.renew_bootstrap("gway-003", minutes=30, public_url=ORIGIN)


def make_provisioner(ledger, tmp_path):
    from gway_remote.watchtower_enrollment import Provisioner
    from tests.bootstrap.fakes import MemoryWireGuard
    config = tmp_path / "hub.conf"
    config.write_text("[Interface]\nAddress = 10.90.0.1/24\n")
    return Provisioner(ledger, config, tmp_path / "backups", MemoryWireGuard())


def enroll(provisioner, ledger, device, key):
    receipt = ledger.register(device, public_url=ORIGIN)
    peer = provisioner.enroll(device, key, receipt["url"].rsplit("/", 1)[-1])
    return peer, receipt


def test_reset_dry_run_isolation_and_repeat(ledger, tmp_path):
    provisioner = make_provisioner(ledger, tmp_path)
    first, receipt = enroll(provisioner, ledger, "gway-003", "A" * 43 + "=")
    other, _ = enroll(provisioner, ledger, "gway-006", "B" * 43 + "=")
    before = provisioner.config.read_bytes()
    db_before = ledger.path.read_bytes()
    assert provisioner.reset("gway-003", dry_run=True)["state"] == "would_reset"
    assert provisioner.config.read_bytes() == before
    assert ledger.path.read_bytes() == db_before
    with pytest.raises(PermissionError):
        provisioner.reset("gway-003")
    assert provisioner.reset("gway-003", authorized=True)["state"] == "completed"
    assert first.public_key not in provisioner.wireguard.peers
    assert provisioner.wireguard.has_peer(other.public_key, other.address)
    assert other.public_key in provisioner.config.read_text()
    assert ledger.registration_status("gway-003")[0]["enrollment"] == "absent"
    assert ledger.bootstrap_status("gway-003")[0]["id"] == receipt["id"]
    with ledger._connect() as db:
        assert db.execute("SELECT state FROM operations WHERE id=?", (first.operation_id,)).fetchone()[0] == "committed"
    assert provisioner.reset("gway-003", authorized=True)["state"] == "completed"
    assert ledger.register("gway-003", public_url=ORIGIN, profile="ocpp-satellite-v3")


def test_interrupted_reset_fences_issuance_until_reconciled(ledger, tmp_path, monkeypatch):
    provisioner = make_provisioner(ledger, tmp_path)
    first, _ = enroll(provisioner, ledger, "gway-003", "A" * 43 + "=")
    original = provisioner.wireguard.remove_peer
    def fail(_):
        raise OSError("interrupted runtime")
    monkeypatch.setattr(provisioner.wireguard, "remove_peer", fail)
    with pytest.raises(OSError):
        provisioner.reset("gway-003", authorized=True)
    assert ledger.registration_status("gway-003")[0]["reset"] == "pending"
    assert first.public_key in provisioner.wireguard.peers
    with pytest.raises(ValueError, match="reset pending"):
        ledger.register("gway-003", public_url=ORIGIN)
    monkeypatch.setattr(provisioner.wireguard, "remove_peer", original)
    assert provisioner.reset("gway-003", authorized=True)["resuming"] is True
    assert ledger.registration_status("gway-003")[0]["reset"] == "completed"


def test_reset_refuses_explicit_hold_and_unowned_config(ledger, tmp_path):
    from gway_remote.watchtower_exec_eligibility import DDL
    provisioner = make_provisioner(ledger, tmp_path)
    peer, _ = enroll(provisioner, ledger, "gway-003", "A" * 43 + "=")
    with ledger._transaction() as db:
        db.execute(DDL)
        db.execute("INSERT INTO execution_eligibility VALUES(?,?,?,?,?)",
                   ("gway-003", "", 0, "now", "root"))
    with pytest.raises(ValueError, match="explicit execution hold"):
        provisioner.reset("gway-003", authorized=True)
    assert provisioner.wireguard.has_peer(peer.public_key, peer.address)
    with ledger._transaction() as db:
        db.execute("DELETE FROM execution_eligibility WHERE device='gway-003'")
    provisioner.config.write_text(provisioner.config.read_text().replace("# Device = gway-003", "# manual edit"))
    with pytest.raises(ValueError, match="configuration differs"):
        provisioner.reset("gway-003", authorized=True)
    assert ledger.registration_status("gway-003")[0]["enrollment"] == "active"


def test_concurrent_renewal_leaves_one_live_session(ledger):
    from concurrent.futures import ThreadPoolExecutor
    ledger.register("gway-003", public_url=ORIGIN)
    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(lambda _: ledger.renew_bootstrap("gway-003", minutes=30, public_url=ORIGIN), range(4)))
    assert len([row for row in ledger.bootstrap_status("gway-003") if not row["revoked_at"]]) == 1
