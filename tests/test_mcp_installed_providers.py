import json
from types import SimpleNamespace

import pytest

from gway_remote import mcp_installed_providers
from gway_remote.mcp_installed_providers import discover_installed_providers


def test_empty_installation(tmp_path):
    assert discover_installed_providers(str(tmp_path / "missing")) == ()


@pytest.fixture
def provider_owners(tmp_path, monkeypatch):
    """Override only administrative UIDs in discovery, keeping real modes and sizes."""
    owners = {}

    class ProviderPath(type(tmp_path)):
        def lstat(self):
            info = super().lstat()
            if self == tmp_path or (self.parent == tmp_path and self.suffix == ".json"):
                return SimpleNamespace(st_uid=owners.get(self, 0), st_mode=info.st_mode,
                                       st_size=info.st_size)
            return info

    monkeypatch.setattr(mcp_installed_providers, "Path", ProviderPath)
    return owners


def test_discover_and_remove(tmp_path, provider_owners):
    executable = tmp_path / "provider"
    executable.write_text("#!/bin/sh\nexit 0\n")
    executable.chmod(0o755)
    manifest = tmp_path / "odoo.json"
    manifest.write_text(json.dumps({
        "source_id": "odoo",
        "revision": "a" * 40,
        "executable": str(executable),
        "argv": [str(executable), "--stdio"],
    }))
    result = discover_installed_providers(str(tmp_path))
    assert len(result) == 1
    assert result[0].source_id == "odoo"
    manifest.unlink()
    assert discover_installed_providers(str(tmp_path)) == ()


def test_reject_writable_directory(tmp_path, provider_owners):
    tmp_path.chmod(0o777)
    with pytest.raises(ValueError, match="untrusted provider installation"):
        discover_installed_providers(str(tmp_path))


def test_reject_untrusted_directory_owner(tmp_path, provider_owners):
    tmp_path.chmod(0o700)
    provider_owners[tmp_path] = 1001
    with pytest.raises(ValueError, match="untrusted provider installation directory"):
        discover_installed_providers(str(tmp_path))


@pytest.mark.parametrize("uid,mode", [(1001, 0o600), (0, 0o620), (0, 0o602)])
def test_reject_untrusted_manifest_before_parsing(tmp_path, provider_owners, uid, mode):
    manifest = tmp_path / "example.json"
    manifest.write_text("not JSON")
    manifest.chmod(mode)
    provider_owners[manifest] = uid
    with pytest.raises(ValueError, match="untrusted provider manifest"):
        discover_installed_providers(str(tmp_path))


def test_runtime_policy_is_not_a_provider_manifest(tmp_path, provider_owners):
    """Root-managed runtime inputs must not be interpreted as a tool source."""
    executable = tmp_path / "agent-mcp"
    executable.write_text("#!/bin/sh\\nexit 0\\n")
    executable.chmod(0o755)
    (tmp_path / "agentops.json").write_text(json.dumps({
        "source_id": "agentops",
        "revision": "a" * 40,
        "executable": str(executable),
        "argv": [str(executable)],
    }))
    (tmp_path / "agentops.runtime.json").write_text(json.dumps({
        "workspace": "/private/workspaces",
        "agent_executable": "/private/bin/agent",
    }))
    registrations = discover_installed_providers(str(tmp_path))
    assert len(registrations) == 1
    assert registrations[0].source_id == "agentops"
    (tmp_path / "unknown.json").write_text("{}")
    with pytest.raises(ValueError, match="invalid provider manifest"):
        discover_installed_providers(str(tmp_path))
