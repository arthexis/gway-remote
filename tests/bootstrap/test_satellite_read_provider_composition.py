"""Static and executable composition boundary checks without real installers."""
from pathlib import Path
import subprocess


def test_read_provider_mode_is_explicit_and_no_deployment_grant():
    root = Path(__file__).resolve().parents[2]
    path = root / "scripts/provision-satellite.sh"
    subprocess.run(["sh", "-n", str(path)], check=True)
    source = path.read_text()
    assert 'if [ "$mode" = --apply-read-provider ]; then' in source
    assert source.count('"ocpp_csms_mcp_default_read":true') == 1
    assert '"ocpp_csms_mcp_execute":true' not in source
    assert "ocpp_csms_mcp_deployment_checkout" not in source
    assert source.count('"ocpp_discover_dhcp_enabled":false') == 2
    assert source.count('"ocpp_discover_wired_auto":false') == 2
    assert "GWAY_REMOTE_SKIP_MCP=1" in source


def test_v2_inventory_is_explicit_and_keeps_non_ocpp_authorities_denied():
    import json
    root = Path(__file__).resolve().parents[2]
    def profile(name):
        inventory = json.loads((root / "ansible/inventory" / name).read_text())
        return inventory["all"]["children"]["satellite_staging"]["vars"]["satellite_profile"]
    old = profile("satellite-staging.yml")
    new = profile("satellite-staging-v2.yml")
    assert old["version"] == 1
    assert new["version"] == 2
    assert new["mcp_default_read"] is True
    assert new["components"][0]["revision"] == "507da1da1601959590bcf02c7437c775617e698d"
    assert old["components"][1] == new["components"][1]
    for key in ("agentops", "discover_dhcp", "discover_wired_auto", "remote_managed_repositories"):
        assert not old[key] and not new[key]
    source = (root / "scripts/provision-satellite.sh").read_text()
    assert 'inventory=ansible/inventory/satellite-staging-v2.yml' in source
    assert '-i "$inventory"' in source
