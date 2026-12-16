#!/bin/sh
# Local console composition. Owner installers retain their native stdout,
# stderr, locking, rollback and verification. No enrollment or authority grant.
set -eu
if [ "$#" -ne 4 ] || { [ "$1" != --apply ] && [ "$1" != --apply-read-provider ]; }; then
    echo "Usage: sh scripts/provision-satellite.sh [--apply|--apply-read-provider] REMOTE_REVISION CSMS_CHECKOUT REPORTS_CHECKOUT" >&2
    exit 2
fi
root=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
mode=$1
inventory=ansible/inventory/satellite-staging.yml
if [ "$mode" = --apply-read-provider ]; then
    inventory=ansible/inventory/satellite-staging-v2.yml
fi
revision=$2
node=$(hostname -s)
case "$node" in gway-003|gway-006) ;; *) echo 'Unsupported satellite' >&2; exit 2;; esac
csms=$3
reports=$4
export PYTHONUNBUFFERED=1
export PYTHONDONTWRITEBYTECODE=1

# JSON avoids interpreting checkout paths as Ansible variable syntax.
vars=$(python3 -c 'import json,sys; print(json.dumps(dict(satellite_action="preflight", satellite_console_approved=True, satellite_remote_revision=sys.argv[1], satellite_csms_checkout=sys.argv[2], satellite_reports_checkout=sys.argv[3])))' "$revision" "$csms" "$reports")
(
    cd "$root"
    ansible-playbook -i "$inventory" \
        ansible/playbooks/provision-satellite.yml --limit "$node" -e "$vars"
)

printf '\n=== GWay Remote ===\n'
(
    cd "$root"
    GWAY_REMOTE_SKIP_MCP=1 ./deploy.sh
)
printf '\n=== OCPP CSMS ===\n'
(
    cd "$csms"
    # The new profile selects read-only only when there is no durable policy.
    # Older issued bootstrap artifacts continue to use --apply and their
    # immutable checkout. This does not publish a deployment declaration.
    if [ "$mode" = --apply-read-provider ]; then
        ./deploy.sh --no-private-diag-probe -- -e '{"ocpp_discover_dhcp_enabled":false,"ocpp_discover_wired_auto":false,"ocpp_discover_direct_pair":[],"ocpp_discover_wired_scope":[],"ocpp_discover_duplicate_recovery":[],"ocpp_csms_mcp_default_read":true}'
    else
        ./deploy.sh --no-private-diag-probe -- -e '{"ocpp_discover_dhcp_enabled":false,"ocpp_discover_wired_auto":false,"ocpp_discover_direct_pair":[],"ocpp_discover_wired_scope":[],"ocpp_discover_duplicate_recovery":[]}'
    fi
)
printf '\n=== OCPP Reports ===\n'
(
    cd "$reports"
    OCPP_REPORTS_NGINX_ENABLED=false \
    OCPP_REPORTS_DIAGNOSTICS_NGINX_ENABLED=false \
    OCPP_REPORTS_LOCAL_INGEST_ENABLED=false ./deploy.sh --satellite
)

printf '\n=== Local service verification ===\n'
systemctl is-active ocpp-csms.service
systemctl is-active ocpp-discover.service
echo "Owner installers completed; enrollment, uplink, forwarding and field acceptance require independent evidence."
