"""Hermetic P1 remote-only URL, proof, stage and backward-compatibility contracts."""
import base64
from pathlib import Path
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
import hashlib
import json
import subprocess
import threading
from types import SimpleNamespace

import pytest

from gway_remote import bootstrap_remote_only as proof
from gway_remote import bootstrap_script as recipe
from gway_remote import managed_satellite
from gway_remote import watchtower_enrollment_http as http
from gway_remote.watchtower_enrollment import Provisioner
from gway_remote.watchtower_enrollment_ledger import EnrollmentRejected
from tests.bootstrap.fakes import MemoryWireGuard

ORIGIN = "https://register.gelectriic.com"
DEVICE = "gway-014"
KEY = base64.b64encode(bytes(range(32))).decode()
HUB = base64.b64encode(bytes(range(1, 33))).decode()
PROFILE = recipe.REMOTE_ONLY_PROFILE


def issue(ledger, device=DEVICE, **kwargs):
    issued = ledger.register(device, public_url=ORIGIN, profile=PROFILE, **kwargs)
    return issued, issued["url"].rsplit("/", 1)[-1]


@pytest.fixture
def host(tmp_path):
    key = tmp_path / "host"
    subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(key)], check=True)
    return key, " ".join(key.with_suffix(".pub").read_text().split()[:2])


@pytest.fixture
def provisioner(ledger, tmp_path):
    config = tmp_path / "hub.conf"
    config.write_text("[Interface]\nAddress = 10.90.0.1/24\n")
    return Provisioner(ledger, config, tmp_path / "backups", MemoryWireGuard())


def test_remote_only_pins_recipe_and_client(ledger, host):
    issued, secret = issue(ledger)
    session = ledger.bootstrap_session(secret)
    assert session["installer_revision"] == recipe.REMOTE_ONLY_REVISION
    client = Path(recipe.__file__).with_name("wireguard_satellite.py").read_bytes()
    assert session["client_sha256"] == hashlib.sha256(client).hexdigest()
    script = recipe.render_bootstrap_script(secret, DEVICE, HUB, profile=PROFILE,
                                            relay_public_key=host[1],
                                            client_sha256=session["client_sha256"])
    subprocess.run(["sh", "-n"], input=script, check=True)
    text = script.decode()
    assert text.index("sha256sum \"$temp/client.py\"") < text.index('client.py" bootstrap')
    assert text.index("scripts/provision-remote-only.sh") < text.index('client.py" remote-only-complete')
    assert "not yet implemented" not in text
    assert "collector --device" not in text
    assert "ocpp-csms" not in text
    assert "AgentOps" not in text
    assert "git archive --format=tar HEAD -- gway_remote" in text
    assert "readlink /opt/gway-remote/gway_remote" in text
    receipt = ledger.bootstrap_status(DEVICE)[0]
    assert receipt["id"] == issued["id"] and receipt["wireguard_enrolled_at"] is None
    assert receipt["execution_terminal"] == "unverified"
    assert secret not in str(receipt)
    with pytest.raises(ValueError):
        recipe.render_bootstrap_script(secret, DEVICE, HUB, profile=PROFILE, relay_public_key=host[1])


@pytest.mark.parametrize("device", ["gway-001", "gway-01", "ocpp-abb-1", "../escape"])
def test_remote_only_rejects_unsupported_targets(ledger, device):
    with pytest.raises(ValueError):
        issue(ledger, device)
    assert not ledger.bootstrap_status()


@pytest.mark.parametrize("flags", [{"repair_host_identity": True}, {"replace": True}])
def test_remote_only_is_fresh_only(ledger, flags):
    with pytest.raises(ValueError):
        issue(ledger, **flags)
    assert not ledger.bootstrap_status()


def test_immutable_profile_renewal(ledger):
    issued, secret = issue(ledger, "gway-1000")
    before = ledger.bootstrap_session(secret)
    renewed = ledger.renew_bootstrap("gway-1000", minutes=15, public_url=ORIGIN)
    token = renewed["url"].rsplit("/", 1)[-1]
    after = ledger.bootstrap_session(token)
    assert before["profile"] == after["profile"]
    assert before["client_sha256"] == after["client_sha256"]
    assert before["installer_revision"] == after["installer_revision"]
    with pytest.raises(EnrollmentRejected):
        ledger.bootstrap_session(secret)
    with ledger._transaction() as db:
        db.execute("UPDATE bootstrap_sessions SET client_sha256=? WHERE id=?",
                   ("f" * 64, renewed["id"]))
    with pytest.raises(ValueError, match="recipe changed"):
        ledger.renew_bootstrap("gway-1000", minutes=15, public_url=ORIGIN)


def signature(host, secret, digest):
    result = subprocess.run(["ssh-keygen", "-Y", "sign", "-f", str(host[0]), "-n", proof.NAMESPACE],
                            input=proof.signed_message(secret, DEVICE, KEY, digest),
                            capture_output=True, check=True)
    return result.stdout.decode("ascii")


def test_remote_only_http_lifecycle(ledger, provisioner, host, monkeypatch):
    issued, secret = issue(ledger)
    session = ledger.bootstrap_session(secret)
    provisioner.enroll(DEVICE, KEY, secret, ssh_host_key=host[1])
    with pytest.raises(EnrollmentRejected):
        ledger.collector_session_identity(secret, DEVICE, KEY)
    with pytest.raises(EnrollmentRejected):
        ledger.complete_bootstrap(secret, DEVICE, KEY)
    with pytest.raises(EnrollmentRejected):
        ledger.complete_bootstrap(secret, DEVICE, KEY, profile=PROFILE, managed_host_key=host[1])
    receipt = ledger.bootstrap_status(DEVICE)[0]
    assert receipt["wireguard_enrolled_at"] and receipt["runtime_configured_at"] is None
    assert receipt["eligibility_admitted_at"] is None

    # No privileged actions; verify the real SSH signature with disposable keys
    # and isolate the existing production transport probe behind its boundary.
    state = {"fail": True, "calls": 0}
    def prepare(ledger_arg, token, device, wg_key, host_key, *, profile):
        assert (ledger_arg, token, device, wg_key, host_key, profile) == (
            ledger, secret, DEVICE, KEY, host[1], PROFILE)
        state["calls"] += 1
        if state["fail"]:
            raise PermissionError("probe refused")
    monkeypatch.setattr(managed_satellite, "prepare_transport", prepare)
    monkeypatch.setattr(managed_satellite, "relay_public_key", lambda: host[1])
    monkeypatch.setattr(http, "subprocess", SimpleNamespace(
        run=lambda *a, **kw: SimpleNamespace(stdout=HUB),
        SubprocessError=subprocess.SubprocessError))
    handler = http.make_handler(provisioner, public_url=ORIGIN,
                                wireguard_endpoint="register.gelectriic.com:51820")
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    worker = threading.Thread(target=server.serve_forever, daemon=True)
    worker.start()
    path = "/v1/bootstrap/" + secret

    def request(method, route, body=None):
        conn = HTTPConnection("127.0.0.1", server.server_address[1], timeout=5)
        try:
            conn.request(method, route, body=None if body is None else json.dumps(body),
                         headers={"Content-Type": "application/json"})
            reply = conn.getresponse()
            return reply.status, reply.read()
        finally:
            conn.close()

    try:
        status, client = request("GET", path + "/client.py")
        assert status == 200 and hashlib.sha256(client).hexdigest() == session["client_sha256"]
        status, script = request("GET", path)
        assert status == 200 and session["client_sha256"].encode() in script
        with ledger._transaction() as db:
            db.execute("UPDATE bootstrap_sessions SET client_sha256=? WHERE id=?", ("f" * 64, issued["id"]))
        assert request("GET", path)[0] == request("GET", path + "/client.py")[0] == 404
        with ledger._transaction() as db:
            db.execute("UPDATE bootstrap_sessions SET client_sha256=? WHERE id=?",
                       (session["client_sha256"], issued["id"]))
        payload = {"device": DEVICE, "public_key": KEY, "profile": PROFILE}
        assert request("POST", path + "/complete", payload)[0] == 400
        wrong = {**payload, "signature": signature(host, secret, "f" * 64)}
        assert request("POST", path + "/complete", wrong)[0] == 403
        assert state["calls"] == 0
        correct = {**payload, "signature": signature(host, secret, session["client_sha256"])}
        assert request("POST", path + "/complete", correct)[0] == 403
        assert state["calls"] == 1
        receipt = ledger.bootstrap_status(DEVICE)[0]
        assert receipt["runtime_configured_at"]
        assert receipt["transport_verified_at"] is receipt["eligibility_admitted_at"] is None
        assert ledger.registration_status(DEVICE)[0]["execution_eligibility"] == "not eligible"
        state["fail"] = False
        code, raw = request("POST", path + "/complete", correct)
        assert code == 200
        assert json.loads(raw) == {"complete": True, "profile": PROFILE,
                                  "installer_revision": session["installer_revision"],
                                  "client_sha256": session["client_sha256"],
                                  "wireguard_enrolled": True, "runtime_configured": True,
                                  "transport_verified": True, "execution_eligibility": "eligible",
                                  "execution_terminal": "unverified"}
        receipt = ledger.bootstrap_status(DEVICE)[0]
        assert receipt["transport_verified_at"] == receipt["eligibility_admitted_at"]
        assert ledger.registration_status(DEVICE)[0]["execution_eligibility"] == "eligible"
        assert request("POST", path + "/complete", correct)[0] == 403
        assert state["calls"] == 2
        assert request("GET", path)[0] == 404
        with pytest.raises(ValueError):
            issue(ledger)
    finally:
        server.shutdown()
        server.server_close()
        worker.join(timeout=2)


def test_revocation_after_runtime_proof_never_admits(ledger, provisioner, host):
    issued, secret = issue(ledger)
    provisioner.enroll(DEVICE, KEY, secret, ssh_host_key=host[1])
    ledger.record_remote_only_runtime(secret, DEVICE, KEY, host[1])
    ledger.revoke_bootstrap(issued["id"])
    with pytest.raises(EnrollmentRejected):
        ledger.complete_bootstrap(secret, DEVICE, KEY, profile=PROFILE, managed_host_key=host[1])
    receipt = ledger.bootstrap_status(DEVICE)[0]
    assert receipt["runtime_configured_at"] and not receipt["transport_verified_at"]
    assert ledger.registration_status(DEVICE)[0]["execution_eligibility"] == "not eligible"


def test_emergency_hold_never_cleared(ledger, provisioner, host):
    from gway_remote.watchtower_exec_eligibility import DDL
    issued, secret = issue(ledger)
    provisioner.enroll(DEVICE, KEY, secret, ssh_host_key=host[1])
    with ledger._transaction() as db:
        db.execute(DDL)
        db.execute("INSERT INTO execution_eligibility(device,host_public_key,enabled,updated_at,updated_by) "
                   "VALUES(?,?,0,?,?)", (DEVICE, host[1], "2026-12-19T00:00:00+00:00", "test-hold"))
    ledger.record_remote_only_runtime(secret, DEVICE, KEY, host[1])
    with pytest.raises(EnrollmentRejected):
        ledger.complete_bootstrap(secret, DEVICE, KEY, profile=PROFILE, managed_host_key=host[1])
    receipt = ledger.bootstrap_status(DEVICE)[0]
    assert receipt["transport_verified_at"] is None and receipt["eligibility_admitted_at"] is None
    assert ledger.registration_status(DEVICE)[0]["execution_eligibility"] == "not eligible"
