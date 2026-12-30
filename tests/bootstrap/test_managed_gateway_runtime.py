"""Regression coverage for the production root/relay privilege boundary."""
import argparse
import io
import json
import logging
from pathlib import Path
from types import SimpleNamespace

import pytest

from gway_remote import managed_satellite, watchtower_enrollment_http
from gway_remote.cli import security


@pytest.fixture
def gateway_release(tmp_path, monkeypatch):
    root = tmp_path / "gateway"
    release = root / "releases" / ("a" * 40)
    package = release / "gway_remote"
    package.mkdir(parents=True)
    for name in ("__init__.py", "watchtower_exec_service.py", "watchtower_exec_transport.py"):
        (package / name).write_text("")
    (root / "current").symlink_to(release, target_is_directory=True)
    monkeypatch.setattr(managed_satellite, "GATEWAY_ROOT", root)
    # CI need not run as root. Simulate the deployed root ownership only for
    # this fixture, retaining the actual file type and permission bits.
    original = Path.lstat

    def root_owned(path):
        info = original(path)
        if path == root or root in path.parents:
            return SimpleNamespace(st_mode=info.st_mode, st_uid=0)
        return info

    monkeypatch.setattr(Path, "lstat", root_owned)
    return release


def test_probe_uses_activated_runtime_and_actual_service_identity(gateway_release, monkeypatch):
    calls = []
    monkeypatch.setattr(managed_satellite.pwd, "getpwuid",
                        lambda uid: SimpleNamespace(pw_name="gway-mcp-gateway"))

    def run(argv, **kwargs):
        calls.append(argv)
        if argv[0] == "systemctl":
            return SimpleNamespace(stdout="gway-mcp-gateway\n")
        request = json.loads(kwargs["input"])["request"]
        assert request["operation"] == "limits"
        assert argv[:4] == ["runuser", "-u", "gway-mcp-gateway", "--"]
        assert argv[-1] == str(gateway_release)
        assert "gway-remote-watchtower" not in argv[-1]
        return SimpleNamespace(stdout=json.dumps({
            "node": request["node"], "request_id": request["request_id"],
            "concurrent_jobs_per_node": 1,
        }))

    monkeypatch.setattr(managed_satellite.subprocess, "run", run)
    managed_satellite._probe({"node": "gway-003"}, 994)
    assert len(calls) == 2


def test_probe_rejects_writable_runtime(gateway_release):
    (gateway_release / "gway_remote" / "__init__.py").chmod(0o666)
    with pytest.raises(PermissionError, match="unsafe gateway runtime module"):
        managed_satellite._gateway_probe_source()


def test_probe_rejects_release_outside_managed_root(gateway_release, tmp_path):
    current = managed_satellite.GATEWAY_ROOT / "current"
    outside = tmp_path / "outside"
    outside.mkdir()
    current.unlink()
    current.symlink_to(outside, target_is_directory=True)
    with pytest.raises(PermissionError, match="unsafe gateway release target"):
        managed_satellite._gateway_probe_source()


def test_register_missing_settings_reports_original_failure(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(security.os, "geteuid", lambda: 0)
    parser = argparse.ArgumentParser()
    args = SimpleNamespace(command="register", settings=tmp_path / "absent")
    with pytest.raises(SystemExit) as exc:
        security.dispatch(args, parser)
    assert exc.value.code == 1
    assert "Watchtower registration unavailable: ValueError" in capsys.readouterr().err


def test_completion_logs_stage_not_secret(monkeypatch, caplog):
    from gway_remote import bootstrap_remote_only
    from gway_remote.bootstrap_script import REMOTE_ONLY_PROFILE
    bearer = "a" * 48
    signature = "private-signature-marker"
    profile = REMOTE_ONLY_PROFILE
    ledger = SimpleNamespace(bootstrap_session=lambda _: {"profile": profile, "device":"gway-003"},
                             record_remote_only_runtime=lambda *a:None)
    handler = watchtower_enrollment_http.make_handler(
        SimpleNamespace(ledger=ledger), public_url="https://example.invalid",
        wireguard_endpoint="example.invalid:51820")
    request = object.__new__(handler)
    request.path = "/v1/bootstrap/" + bearer + "/complete"
    body = json.dumps({"device": "gway-003", "public_key": "public",
                       "profile": profile, "signature": signature}).encode()
    request.headers = {"Content-Length": str(len(body))}
    request.rfile = io.BytesIO(body)
    replies = []
    request._send = lambda status, payload: replies.append((status, payload))
    monkeypatch.setattr(watchtower_enrollment_http, "validate_enrollment",
                        lambda _: ("gway-003", "public", bearer))
    monkeypatch.setattr(bootstrap_remote_only, "verify_host_proof", lambda *a, **kw: "host")

    def denied(*args, **kwargs):
        raise PermissionError(signature + bearer)

    monkeypatch.setattr(managed_satellite, "prepare_transport", denied)
    with caplog.at_level(logging.WARNING):
        request.do_POST()
    assert replies == [(403, {"error": "enrollment_rejected"})]
    assert "stage=restricted_transport category=PermissionError" in caplog.text
    assert bearer not in caplog.text and signature not in caplog.text
