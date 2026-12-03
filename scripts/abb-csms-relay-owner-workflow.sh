#!/usr/bin/env bash
# Only for the approved owner workflow and existing pinned Bastion route.
set -euo pipefail
[[ "$#" == 2 && "$(hostname -s)" == gway-001 ]] || exit 2
mode=$1
revision=$2
case "$mode" in plan|apply|rollback) ;; *) exit 2 ;; esac
[[ "$revision" =~ ^[a-f0-9]{40}$ ]] || exit 2
ssh -T -o BatchMode=yes -o StrictHostKeyChecking=yes -o ConnectTimeout=10 ocpp-abb-1 \
  "bash -s -- '$mode' '$revision'" <<'ABB_OPERATOR'
set -euo pipefail
[[ "$(hostname -s)" == ocpp-abb-1 && "$(id -un)" == ubuntu ]] || exit 2
case "$1" in plan|apply|rollback) ;; *) exit 2 ;; esac
[[ "$2" =~ ^[a-f0-9]{40}$ ]] || exit 2
# Same existing administrative identity as the previous approved receiver
# install. Do not change the authorization or accept caller-supplied code.
sudo -n /bin/bash -s -- "$1" "$2" <<'ABB_PACKAGE'
set -euo pipefail
umask 077
mode=$1
revision=$2
[[ "$(id -u)" == 0 && "$(hostname -s)" == ocpp-abb-1 ]] || exit 2
[[ "$revision" =~ ^[a-f0-9]{40}$ ]] || exit 2
case "$mode" in plan|apply|rollback) ;; *) exit 2 ;; esac
source="$(mktemp -d /root/gway-abb-receiver.XXXXXXXX)"
trap 'rm -rf -- "$source"' EXIT
GIT_TERMINAL_PROMPT=0 timeout 35 git clone --quiet --depth=1 --single-branch \
  --branch main https://github.com/arthexis/gway-remote.git "$source"
[[ "$(git -C "$source" rev-parse HEAD)" == "$revision" ]] || exit 4
args=()
if [[ "$mode" != plan ]]; then args=("--$mode"); fi
# Reproduced independently from git archive (the approved #845 receiver).
prior=11c7ac2cf704930c751a7b092778f972bef9eabf0b6aa4977f7706356596c0d6
/usr/bin/python3 -B "$source/scripts/abb-relay-package-transition.py" \
  --expected-revision "$revision" --previous-package-sha256 "$prior" "${args[@]}"
ABB_PACKAGE
ABB_OPERATOR
