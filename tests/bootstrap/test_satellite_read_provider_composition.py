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
