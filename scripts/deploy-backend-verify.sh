#!/usr/bin/env bash
set -euo pipefail
export EXPECTED_SHA="$GITHUB_SHA"
# Independently recheck Watchtower after both installers complete.
[[ "$EXPECTED_SHA" =~ ^[0-9a-f]{40}$ ]]
observed="$(ssh -T -o BatchMode=yes -o StrictHostKeyChecking=yes -o ConnectTimeout=8 -o ServerAliveInterval=5 -o ServerAliveCountMax=2 gelectriic.com 'systemctl is-active --quiet gway-mcp-link.service && systemctl is-active --quiet gway-mcp-gateway.service && readlink /opt/gway-mcp/current')"
if [[ $# == 0 ]]; then
  [[ "$observed" == "releases/$EXPECTED_SHA" ]]
else
  [[ $# == 2 && "$1" == --preserve-watchtower && "$2" =~ ^[0-9a-f]{40}$ ]]
  [[ "$observed" == "releases/$2" ]]
fi

set -euo pipefail
# Watchtower's private bridge terminates at this node on 127.0.0.1:8770.
# Inspect the *running* immutable backend, not the checkout or the
# Watchtower gateway release; neither proves effective tool discovery.
python3 - <<'PY'
from pathlib import Path
import subprocess
import os

processes = subprocess.check_output(
    ["ps", "-eo", "args="], text=True).splitlines()
candidates = []
for line in processes:
    parts = line.split()
    if (len(parts) >= 4 and parts[0] == "/usr/bin/python3"
            and parts[1] == "-I" and parts[-1] == "mcp_http"
            and parts[2].startswith("/opt/gway-mcp/")
            and parts[2].endswith("/run.py")):
        candidates.append(Path(parts[2]).resolve(strict=True))
if len(candidates) != 1:
    raise SystemExit(
        f"Expected exactly one active isolated gway-001 MCP backend; found {len(candidates)}")
release = candidates[0].parent
if release.parent != Path("/opt/gway-mcp/releases"):
    raise SystemExit("Active MCP backend launcher resolves outside immutable releases")
if release.name != os.environ["EXPECTED_SHA"]:
    raise SystemExit(f"Active MCP revision drift: {release.name}")
legacy = ("agent_list_issues", "agent_status", "agent_preview",
          "agent_submit", "agent_observe")
for module_name in ("mcp_agent.py", "mcp_bearer_gateway.py", "mcp_gateway_catalog.py"):
    module = release / "gway_remote" / module_name
    if not module.is_file():
        raise SystemExit(f"Missing active MCP module: {module}")
    source = module.read_text()
    if any(f'"name": "{name}"' in source for name in legacy):
        raise SystemExit(f"Retired AgentOps tool still advertised by {module}")
print("Active gway-001 MCP backend has expected revision and no retired AgentOps tools")
PY

set -euo pipefail
export XDG_RUNTIME_DIR="/run/user/$(id -u)"
export DBUS_SESSION_BUS_ADDRESS="unix:path=$XDG_RUNTIME_DIR/bus"
python3 - <<'PY'
import json
from urllib.request import Request, build_opener, ProxyHandler
from gway_remote.activity_feed_cli import NoRedirect
from gway_remote.deployment import local_api_token
try:
    req = Request("https://remote.arthexis.com/api/v1/feed/events?limit=1",
                  headers={"Authorization":"Bearer "+local_api_token()})
    with build_opener(ProxyHandler({}), NoRedirect()).open(req, timeout=8) as response:
        raw = response.read(1048577)
        assert response.status == 200 and len(raw) <= 1048576
        items = json.loads(raw)["items"]
        assert items and all("producer" not in item for item in items)
    print("Authenticated mobile Feed: HTTP 200, nonempty receipt page")
except Exception:
    raise SystemExit("Authenticated mobile Feed acceptance failed") from None
PY
