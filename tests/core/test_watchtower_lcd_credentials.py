import json
import os
import pytest

from gway_remote import watchtower_lcd_credentials as credentials
from gway_remote.mcp_bearer import BearerRegistry


def test_provision_reuses_and_never_reissues_revoked(tmp_path, monkeypatch):
    policy = tmp_path / "policy.json"
    policy.write_text(json.dumps({"schema": 1, "grants": {}}))
    directory = tmp_path / "sender"
    directory.mkdir(mode=0o700)
    database = tmp_path / "registry.sqlite3"
    original = credentials.load_operator_grants
    monkeypatch.setattr(credentials, "load_operator_grants",
                        lambda path, **kw: original(path, expected_owner=os.getuid(), **kw))
    args = dict(database=database, policy=policy, directory=directory,
                uid=os.getuid(), gid=os.getgid())
    with pytest.raises(PermissionError):
        credentials.provision(**args)
    assert credentials.provision(**args, allow_issue=True)
    token = (directory / "server-source.token").read_text()
    assert not credentials.provision(**args, allow_issue=True)
    assert (directory / "server-source.token").read_text() == token
    BearerRegistry(database).revoke(token.split("_", 2)[1])
    with pytest.raises(PermissionError):
        credentials.provision(**args, allow_issue=True)
    assert (directory / "server-source.token").read_text() == token


def test_expired_rotation_requires_approval_and_preserves_other_grants(tmp_path, monkeypatch):
    import sqlite3
    policy = tmp_path / "policy.json"
    other = {"source": "other", "targets": ["gway-001"],
             "operations": ["sound.event"], "enabled": True}
    policy.write_text(json.dumps({"schema": 1, "grants": {"other": other}}))
    directory = tmp_path / "sender"
    directory.mkdir(mode=0o700)
    database = tmp_path / "registry.sqlite3"
    original = credentials.load_operator_grants
    monkeypatch.setattr(credentials, "load_operator_grants",
                        lambda path, **kw: original(path, expected_owner=os.getuid(), **kw))
    args = dict(database=database, policy=policy, directory=directory,
                uid=os.getuid(), gid=os.getgid())
    assert credentials.provision(**args, allow_issue=True)
    token = (directory / "server-source.token").read_text()
    key = token.split("_", 2)[1]
    with sqlite3.connect(database) as db:
        db.execute("UPDATE credentials SET expires_at=0 WHERE key_id=?", (key,))
    with pytest.raises(PermissionError):
        credentials.provision(**args, allow_issue=True)
    assert credentials.provision(**args, allow_rotate=True)
    assert (directory / "server-source.token").read_text() != token
    grants = json.loads(policy.read_text())["grants"]
    assert key not in grants
    assert grants["other"] == other
    assert not credentials.provision(**args, allow_rotate=True)
