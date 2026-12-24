#!/usr/bin/env bash
set -euo pipefail
observed="$(readlink /opt/gway-mcp/current)"
if [[ "${2:-}" == --manual ]]; then
  [[ "$observed" =~ ^releases/[0-9a-f]{40}$ ]]
else
  expected="releases/$PUSH_BEFORE"
  [[ "$observed" == "$expected" ]]
fi
case "${1:-}" in
  local)
    export XDG_RUNTIME_DIR="/run/user/$(id -u)"
    export DBUS_SESSION_BUS_ADDRESS="unix:path=$XDG_RUNTIME_DIR/bus"
    systemctl --user is-active --quiet gway-remote-mcp.service
    ;;
  watchtower)
    systemctl is-active --quiet gway-mcp-gateway.service
    systemctl is-active --quiet gway-mcp-link.service
    ;;
  *) exit 2 ;;
esac
