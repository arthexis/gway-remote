#!/usr/bin/env bash
set -euo pipefail
# The dedicated Watchtower runner is the sole ordinary installer transport.
# The pinned installer owns revision, operator, provisioning and lock checks.
script_dir="$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)"
exec sh "$script_dir/watchtower-auto-deploy.sh" "${GITHUB_SHA:?Missing reviewed main revision}"
