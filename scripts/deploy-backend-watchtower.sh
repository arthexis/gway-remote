#!/usr/bin/env bash
set -euo pipefail
TARGET_SHA="$GITHUB_SHA"
set -euo pipefail
test -f scripts/watchtower-auto-deploy.sh
# Never forward a GH token, OAuth bearer, arbitrary shell command,
# unreviewed path, or user-supplied target to Watchtower.
ssh -T -o BatchMode=yes -o StrictHostKeyChecking=yes \
  -o ConnectTimeout=8 -o ServerAliveInterval=20 \
  -o ServerAliveCountMax=2 gelectriic.com \
  "sh -s -- $TARGET_SHA" < scripts/watchtower-auto-deploy.sh
