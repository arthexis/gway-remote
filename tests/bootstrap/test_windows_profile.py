"""Exercise the real ledger and HTTP adapter without issuing any live grants."""
import base64
import hashlib
import json
from types import SimpleNamespace
from urllib.parse import urlsplit
from unittest.mock import Mock

import pytest

from gway_remote.native_package import PROFILE
from gway_remote.watchtower_enrollment import EnrollmentRejected, make_handler

ORIGIN = "https://register.gelectriic.com"
KEY = base64.b64encode(bytes(range(32))).decode()
OTHER = base64.b64encode(bytes(reversed(range(32)))).decode()


def issue(ledger):
    return urlsplit(ledger.register("test-node", profile=PROFILE, public_url=ORIGIN,
                                   windows_public_key=KEY)["url"])


def test_artifact_and_binding(ledger, monkeypatch):
    url = issue(ledger)
    secret = url.path.split("/")[-1]
    handler = make_handler(SimpleNamespace(ledger=ledger), public_url=ORIGIN,
                           wireguard_endpoint="register.gelectriic.com:51820")
    request = object.__new__(handler)
    request.path = url.path
    request._send = Mock()
    monkeypatch.setattr("gway_remote.watchtower_enrollment_http.subprocess.run",
                        Mock(return_value=SimpleNamespace(stdout=OTHER)))
    request.do_GET()
    code, payload = request._send.call_args.args
    assert code == 200 and payload["profile"] == PROFILE
    assert secret not in json.dumps(payload)
    assert url.fragment == "windows=" + hashlib.sha256(base64.b64decode(payload["archive"])).hexdigest()
    assert payload["public_key"] == KEY and payload["server_key"] == OTHER
    request.path += "/client.py"
    request.do_GET()
    assert request._send.call_args.args[0] == 404
    for name, key in (("other-node", KEY), ("test-node", OTHER)):
        with pytest.raises(EnrollmentRejected):
            ledger.reserve(device=name, public_key=key, token=secret, occupied=set())
    enrollment = ledger.reserve(device="test-node", public_key=KEY, token=secret, occupied=set())
    for phase in ("config_written", "runtime_applied", "committed"):
        ledger.advance(enrollment.operation_id, phase)
    with pytest.raises(EnrollmentRejected):
        ledger.bootstrap_session(secret)
    with pytest.raises(EnrollmentRejected):
        ledger.reserve(device="test-node", public_key=KEY, token=secret, occupied=set())
    assert ledger.status()["devices"] == 1


def test_windows_expiry(ledger):
    with pytest.raises(ValueError):
        ledger.register("test-node", profile=PROFILE, minutes=16, public_url=ORIGIN, windows_public_key=KEY)
    secret = issue(ledger).path.split("/")[-1]
    with ledger._transaction() as db:
        db.execute("UPDATE bootstrap_sessions SET expires_at='2000-01-01'")
    with pytest.raises(EnrollmentRejected):
        ledger.reserve(device="test-node", public_key=KEY, token=secret, occupied=set())
