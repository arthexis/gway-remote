#!/usr/bin/env bash
set -euo pipefail
export XDG_RUNTIME_DIR="/run/user/$(id -u)"
export DBUS_SESSION_BUS_ADDRESS="unix:path=$XDG_RUNTIME_DIR/bus"
expected="releases/$PUSH_BEFORE"
[[ "$(readlink /opt/gway-mcp/current)" == "$expected" ]]
systemctl --user is-active --quiet gway-remote-mcp.service
observed="$(ssh -T -o BatchMode=yes -o StrictHostKeyChecking=yes \
  -o ConnectTimeout=8 -o ServerAliveInterval=5 -o ServerAliveCountMax=2 \
  gelectriic.com 'systemctl is-active --quiet gway-mcp-gateway.service && readlink /opt/gway-mcp/current')"
[[ "$observed" == "$expected" ]]
