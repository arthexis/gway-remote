#!/usr/bin/env bash
set -euo pipefail
expected="releases/$PUSH_BEFORE"
[[ "$(readlink /opt/gway-mcp/current)" == "$expected" ]]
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
