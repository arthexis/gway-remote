"""Registration lifecycle overview tests; use a disposable enrollment ledger."""
import pytest

from tests.support.ledger_rows import hold_row
from gway_remote.registration_status import next_action, render_status
from gway_remote.bootstrap_script import REMOTE_ONLY_PROFILE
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
        ledger.register("gway-003", public_url=ORIGIN, profile=REMOTE_ONLY_PROFILE)
    assert ledger.registration_status("gway-003")[0]["enrollment"] == "pending"

def test_renew_preserves_exact_profile_and_is_scoped(ledger):
    first = ledger.register("gway-003", public_url=ORIGIN, profile=REMOTE_ONLY_PROFILE)
    other = ledger.register("gway-006", public_url=ORIGIN)
    following = ledger.renew_bootstrap("gway-003", minutes=30, public_url=ORIGIN)
    assert first["id"] != following["id"]
    assert ledger.bootstrap_session(following["url"].rsplit("/", 1)[-1])["profile"] == REMOTE_ONLY_PROFILE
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
    assert ledger.register("gway-003", public_url=ORIGIN, profile=REMOTE_ONLY_PROFILE)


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
    assert next_action(ledger.registration_status("gway-003")[0]) == "review_reset_plan"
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
        hold_row(db, "gway-003", "", "now", "root")
    assert next_action(ledger.registration_status("gway-003")[0]) == "review_execution_hold"
    assert not ledger.registration_status("gway-006")[0]["execution_hold"]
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

def test_node_revoke_does_not_cancel_standalone_invitation(ledger):
    provision = ledger.invite("gway-003")
    assert ledger.revoke_node_bootstraps("gway-003") == 0
    with ledger._connect() as db:
        assert db.execute("SELECT revoked_at FROM invitations WHERE id=?", (provision["id"],)).fetchone()[0] is None
    assert ledger.reset_unenrolled("gway-003") == 0
    with ledger._connect() as db:
        assert db.execute("SELECT revoked_at FROM invitations WHERE id=?", (provision["id"],)).fetchone()[0] is not None


def test_reset_archives_attestation_and_eligibility_without_transferring_grant(ledger, tmp_path):
    import base64
    import json
    from gway_remote.watchtower_enrollment_ledger import EnrollmentRejected
    blob = bytes((0, 0, 0, 11)) + b"ssh-ed25519" + bytes((0, 0, 0, 32))
    host = "ssh-ed25519 " + base64.b64encode(blob + bytes(range(32))).decode()
    key = base64.b64encode(bytes(range(32))).decode()
    provisioner = make_provisioner(ledger, tmp_path)
    first = ledger.register("gway-003", public_url=ORIGIN, profile=REMOTE_ONLY_PROFILE)
    secret = first["url"].rsplit("/", 1)[-1]
    peer = provisioner.enroll("gway-003", key, secret, ssh_host_key=host)
    ledger.record_remote_only_runtime(secret, "gway-003", key, host)
    assert ledger.complete_bootstrap(secret, "gway-003", key, profile=REMOTE_ONLY_PROFILE, managed_host_key=host)
    assert ledger.registration_status("gway-003")[0]["execution_eligibility"] == "eligible"
    publications = []
    result = provisioner.reset("gway-003", authorized=True,
        publish_inventory=lambda: publications.append(ledger.registration_status("gway-003")[0]["enrollment"]))
    assert publications == ["revoked", "revoked"]
    with ledger._connect() as db:
        prior = json.loads(db.execute("SELECT prior_state FROM provisioning_resets WHERE id=?",
                                     (result["reset_id"],)).fetchone()[0])
        assert prior["host"]["host_public_key"] == host
        assert prior["grant"]["enabled"] == 1
        assert db.execute("SELECT count(*) FROM execution_eligibility").fetchone()[0] == 0
        assert db.execute("SELECT count(*) FROM host_identities").fetchone()[0] == 0
        assert db.execute("SELECT state FROM operations WHERE id=?", (peer.operation_id,)).fetchone()[0] == "committed"
    assert ledger.bootstrap_status("gway-003")[0]["consumed_at"]
    with pytest.raises(EnrollmentRejected):
        ledger.bootstrap_session(secret)
    following = ledger.register("gway-003", public_url=ORIGIN)
    new_host = "ssh-ed25519 " + base64.b64encode(blob + bytes(range(1, 33))).decode()
    new_key = base64.b64encode(bytes(range(1, 33))).decode()
    new_secret = following["url"].rsplit("/", 1)[-1]
    provisioner.enroll("gway-003", new_key, new_secret, ssh_host_key=new_host)
    assert ledger.registration_status("gway-003")[0]["execution_eligibility"] == "not eligible"
    assert ledger.complete_bootstrap(new_secret, "gway-003", new_key)
    assert ledger.registration_status("gway-003")[0]["execution_eligibility"] == "not eligible"


def test_runtime_peer_presence_is_exact_and_malformed_output_fails_closed():
    from types import SimpleNamespace
    from gway_remote.watchtower_enrollment_provisioner import SubprocessWireGuard
    from gway_remote.watchtower_enrollment_ledger import EnrollmentFailure
    key = "A" * 43 + "="
    wireguard = SubprocessWireGuard(runner=lambda *a, **kw: SimpleNamespace(
        stdout=key + "\t10.90.0.2/32 10.90.0.3/32\n"))
    assert wireguard.peer_addresses(key) == {"10.90.0.2/32", "10.90.0.3/32"}
    assert wireguard.peer_addresses("B" * 43 + "=") is None
    wireguard.runner = lambda *a, **kw: SimpleNamespace(stdout="unexpected output")
    with pytest.raises(EnrollmentFailure):
        wireguard.peer_addresses(key)


def test_managed_reset_reenrollment_is_bound_to_fresh_invitation(ledger, tmp_path):
    profile = REMOTE_ONLY_PROFILE
    import base64
    from gway_remote.bootstrap_script import render_bootstrap_script
    from gway_remote.watchtower_enrollment_ledger import EnrollmentRejected
    blob = bytes((0, 0, 0, 11)) + b"ssh-ed25519" + bytes((0, 0, 0, 32))
    host = "ssh-ed25519 " + base64.b64encode(blob + bytes(range(32))).decode()
    other_host = "ssh-ed25519 " + base64.b64encode(blob + bytes(range(1, 33))).decode()
    key = base64.b64encode(bytes(range(32))).decode()
    provisioner = make_provisioner(ledger, tmp_path)
    first = ledger.register("gway-003", public_url=ORIGIN, profile=REMOTE_ONLY_PROFILE)
    old_secret = first["url"].rsplit("/", 1)[-1]
    old = provisioner.enroll("gway-003", key, old_secret, ssh_host_key=host)
    ledger.record_remote_only_runtime(old_secret, "gway-003", key, host)
    assert ledger.complete_bootstrap(old_secret, "gway-003", key, profile=REMOTE_ONLY_PROFILE, managed_host_key=host)
    provisioner.reset("gway-003", authorized=True, publish_inventory=lambda: None)
    new = ledger.register("gway-003", public_url=ORIGIN, profile=profile)
    secret = new["url"].rsplit("/", 1)[-1]
    with pytest.raises(EnrollmentRejected):
        provisioner.enroll("gway-003", key, secret, ssh_host_key=other_host)
    with pytest.raises(EnrollmentRejected):
        ledger.remote_only_session_identity(secret, "gway-003", key)
    peer = provisioner.enroll("gway-003", key, secret, ssh_host_key=host)
    assert peer.operation_id != old.operation_id
    assert next_action(ledger.registration_status("gway-003")[0]) == "inspect_completion"
    assert ledger.remote_only_session_identity(secret, "gway-003", key) == host
    assert ledger.registration_status("gway-003")[0]["execution_eligibility"] == "not eligible"
    ledger.record_remote_only_runtime(secret, "gway-003", key, host)
    assert ledger.complete_bootstrap(secret, "gway-003", key, profile=profile, managed_host_key=host)
    assert ledger.registration_status("gway-003")[0]["execution_eligibility"] == "eligible"
    with ledger._connect() as db:
        assert db.execute("SELECT state FROM operations WHERE id=?", (old.operation_id,)).fetchone()[0] == "committed"
    script = render_bootstrap_script("a" * 43, "gway-003", key, profile=profile,
                                     relay_public_key=host, client_sha256="a"*64).decode()
    assert "--managed-enrollment" in script
    assert script.index("curl -fsSI") < script.index("scripts/provision-remote-only.sh")
