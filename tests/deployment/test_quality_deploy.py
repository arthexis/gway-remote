"""Offline owner recipe preview, no node access."""
from pathlib import Path
import runpy
from types import SimpleNamespace

import pytest


def test_quality_preview(tmp_path, monkeypatch, capsys):
    import json

    script = Path(__file__).resolve().parents[2] / "quality-deploy"
    main = runpy.run_path(str(script))["main"]
    env = main.__globals__
    sha = "a" * 40
    root = tmp_path / ".local/share" / env["REPO"] / "checkouts" / sha
    root.mkdir(parents=True)
    for name in ("quality-deploy", "deploy.sh"):
        (root / name).touch(mode=0o755)
    monkeypatch.setitem(env, "ROOT", root)
    monkeypatch.setitem(env, "HOME", tmp_path)
    monkeypatch.setitem(env, "socket", SimpleNamespace(gethostname=lambda: "gway-004"))
    monkeypatch.setitem(env, "os", SimpleNamespace(geteuid=lambda: 1001, access=lambda *_: True, X_OK=1))
    original = Path.lstat

    def info(path):
        actual = original(path)
        return SimpleNamespace(st_uid=1001, st_mode=actual.st_mode & ~0o022)

    monkeypatch.setattr(Path, "lstat", info)

    responses = {"rev-parse": sha, "status": "", "ls-files": "quality-deploy",
                 "config": "https://github.com/arthexis/" + env["REPO"] + ".git"}
    monkeypatch.setitem(env, "output", lambda *cmd: responses[cmd[1]])
    main(["--preview"])
    assert json.loads(capsys.readouterr().out) == {
        "schema": 1, "revision": sha, "checkout": str(root), "runner": str(root / "quality-deploy")}
    responses["status"] = " M deploy.sh"
    with pytest.raises(SystemExit):
        main(["--preview"])
    responses["status"] = ""
    monkeypatch.setitem(env, "socket", SimpleNamespace(gethostname=lambda: "gway-002"))
    with pytest.raises(SystemExit):
        main(["--preview"])


def test_discovery_and_preview(monkeypatch):
    from gway_remote import mcp_deployment_broker as broker
    from gway_remote import mcp_deployment_resolver as resolver
    from gway_remote import quality_deploy as quality

    monkeypatch.setattr(resolver, "discover_installed_providers", lambda: ())
    monkeypatch.setattr(quality, "socket", SimpleNamespace(gethostname=lambda: "gway-004"))
    monkeypatch.setattr(quality, "os", SimpleNamespace(path=SimpleNamespace(lexists=lambda path: True)))
    pin = {"schema": 1, "revision": "c" * 40, "checkout": "/owner", "runner": "/owner/quality-deploy"}
    monkeypatch.setattr(quality, "read_pin", lambda app, path: pin)
    apps = {row["application"] for row in resolver.deployment_catalog()}
    assert apps == {"ocpp", "ocpp_reports", "gway_remote"}
    for app in apps:
        assert broker.preview(app)["revision"] == pin["revision"]
    with pytest.raises(PermissionError):
        broker.preview("gway_box")
    monkeypatch.setattr(quality, "socket", SimpleNamespace(gethostname=lambda: "gway-002"))
    assert resolver.deployment_catalog() == []
