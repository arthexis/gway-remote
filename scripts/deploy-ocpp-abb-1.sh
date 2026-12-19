#!/usr/bin/env bash
# GitHub runner gway-001 -> existing pinned SSH alias -> ocpp-abb-1.
# This bastion transport is retained for CSMS only.
set -euo pipefail

if [[ $# != 2 ]]; then
  echo "usage: deploy-ocpp-abb-1.sh ocpp-csms {preview|deploy|csms-read-plan|csms-read-apply}" >&2
  exit 2
fi
repo="$1"; mode="$2"
[[ "$repo" == ocpp-csms ]] || { echo "Bastion route requires ocpp-csms" >&2; exit 2; }
case "$mode" in preview|deploy|csms-read-plan|csms-read-apply) ;; *) echo "Invalid mode" >&2; exit 2 ;; esac
[[ "$(hostname -s)" == "gway-001" ]] || { echo "Requires gway-001 runner" >&2; exit 2; }

# SSH uses the pre-existing operator SSH config, with host-key checks enabled.
# The remote script owns all paths/commands, never accepts a caller-supplied path.
ssh -o BatchMode=yes -o StrictHostKeyChecking=yes -o ConnectTimeout=10 ocpp-abb-1 \
  "bash -s -- '$repo' '$mode'" < "$(dirname -- "${BASH_SOURCE[0]}")/deploy-ocpp-abb-1-local.sh"
