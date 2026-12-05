#!/bin/sh
# Fixed owner diagnostic via the reviewed gway-001 Actions transport.
set -eu
unit=gway-mcp-gateway.service
dropin=/run/systemd/system/$unit.d/96-routing-benchmark.conf
mode=${1:-}
sha=${2:-}
run=${3:-}
case "$run" in *[!0-9]*|'') exit 2 ;; esac
[ "${#run}" -le 20 ] || exit 2
cleanup=gway-mcp-routing-benchmark-$run
marker="# gway-routing-benchmark:$run"
case "$mode" in start|report|stop) ;; *) exit 2 ;; esac
case "$sha" in *[!0-9a-f]*|'') exit 2 ;; esac
[ "$#" -eq 3 ] && [ "${#sha}" -eq 40 ] && [ "$(id -un)" = ubuntu ] || exit 2

health() {
  systemctl is-active --quiet "$unit"
  python3 -c '
from urllib.error import HTTPError
from urllib.request import urlopen
try:
    urlopen("http://127.0.0.1:19010/mcp", timeout=4).close()
except HTTPError as exc:
    if exc.code == 405:
        raise SystemExit(0)
raise SystemExit("Watchtower gateway loopback health check failed")
'
}

wait_health() {
  i=0
  until health; do
    i=$((i+1)); [ "$i" -lt 5 ] || return 4
    sleep 1
  done
}

if [ "$mode" = stop ]; then
  # Fixed filename belongs only to this diagnostic; no other units are touched.
  if [ -f "$dropin" ]; then
    [ ! -L "$dropin" ] && grep -Fxq "$marker" "$dropin" || exit 3
    sudo -n systemctl start "$cleanup.service"
    if systemctl is-active --quiet "$cleanup.timer"; then
      sudo -n systemctl stop "$cleanup.timer"
    fi
  fi
  [ ! -e "$dropin" ] && [ ! -L "$dropin" ]
  wait_health
  printf 'watchtower_routing_timers=restored\n'
  exit 0
fi

[ "$(readlink /opt/gway-mcp/current)" = "releases/$sha" ] || exit 3

if [ "$mode" = start ]; then
  health
  [ ! -e "$dropin" ] && [ ! -L "$dropin" ] || exit 3
  if systemctl is-active --quiet "$cleanup.timer"; then
    exit 3
  fi
  # Arm cleanup before writing the transient override, including if SSH/CI dies.
  sudo -n systemd-run --quiet --unit="$cleanup" --on-active=180s \
    /bin/sh -ec 'p=/run/systemd/system/gway-mcp-gateway.service.d/96-routing-benchmark.conf
      if [ -f "$p" ] && [ ! -L "$p" ] && /bin/grep -Fxq "$1" "$p"; then
        /bin/rm -- "$p"
        /bin/systemctl daemon-reload
        /bin/systemctl restart gway-mcp-gateway.service
      fi' sh "$marker"
  sudo -n install -d -m 0755 "/run/systemd/system/$unit.d"
  printf '%s\n[Service]\nEnvironment=GWAY_MCP_ROUTE_TIMING=1\n' "$marker" |
    sudo -n tee "$dropin" >/dev/null
  sudo -n systemctl daemon-reload
  sudo -n systemctl restart "$unit"
  wait_health
  printf 'watchtower_routing_timers=ready\n'
  exit 0
fi

[ -f "$dropin" ] && [ ! -L "$dropin" ] && grep -Fxq "$marker" "$dropin" || exit 3
invocation=$(systemctl show "$unit" --property=InvocationID --value)
case "$invocation" in *[!0-9a-f]*|'') exit 3 ;; esac
[ "${#invocation}" -eq 32 ] || exit 3
# Process only this ephemeral gateway instance and emit aggregate numbers only.
sudo -n journalctl --quiet --no-pager -o cat -n 2000 "_SYSTEMD_INVOCATION_ID=$invocation" |
python3 -c '
import json, statistics, sys
phases = {"discovery_ms": [], "forwarding_ms": []}
prefix = "gway_mcp_directed_timing "
count, incomplete = 0, 0
for line in sys.stdin:
    if not line.startswith(prefix):
        continue
    try:
        event = json.loads(line[len(prefix):])
        if not isinstance(event, dict) or set(event) != set(phases) | {"outcome"}:
            continue
        if event["outcome"] != "forwarded":
            incomplete += 1
            continue
        if any(type(event[p]) is not int or not 0 <= event[p] <= 120000 for p in phases):
            continue
        for p in phases:
            phases[p].append(event[p])
        count += 1
    except ValueError:
        continue
result = {"forwarded": count, "incomplete": incomplete}
for p, values in phases.items():
    result[p] = {"median": statistics.median(values), "max": max(values)} if values else None
print("watchtower_routing_summary=" + json.dumps(result, sort_keys=True))
if not count:
    raise SystemExit("No completed directed MCP calls recorded in the benchmark window")
'
