#!/usr/bin/env bash
set -euo pipefail
TARGET_SHA="$GITHUB_SHA"
set -euo pipefail
test -f scripts/watchtower-auto-deploy.sh
# Dedicated runner uses the same operator, lock and pinned installer.
# The existing SSH path remains the default until workflow admission is enabled.
if [[ "${GWAY_WATCHTOWER_LOCAL:-false}" == "true" ]]; then
  exec sh scripts/watchtower-auto-deploy.sh "$TARGET_SHA"
fi
# Never forward a GH token, OAuth bearer, arbitrary shell command,
# unreviewed path, or user-supplied target to Watchtower.
cat scripts/operator-deploy-lock.sh scripts/watchtower-auto-deploy.sh | ssh -T -o BatchMode=yes -o StrictHostKeyChecking=yes \
  -o ConnectTimeout=8 -o ServerAliveInterval=20 \
  -o ServerAliveCountMax=2 gelectriic.com \
  "sh -s -- $TARGET_SHA"
