#!/usr/bin/env bash
# Root-local execution only. Fixed review source, no request-supplied URL or command.
set -euo pipefail
umask 077
[[ $# == 3 && $(id -u) == 0 ]] || exit 2
phase=$1; node=$2; revision=$3
case "$node" in gway-002|gway-005|gway-003) ;; *) exit 2 ;; esac
case "$phase" in
  node-plan|node-apply) [[ $(hostname -s) == "$node" ]] || exit 2 ;;
  gateway-plan|gateway-apply) [[ ! $(hostname -s) =~ ^gway-[0-9]+$ ]] || exit 2 ;;
  *) exit 2 ;;
esac
[[ "$revision" =~ ^[0-9a-f]{40}$ ]] || exit 2
# No execution from the worker that would have to drain itself, even for staging.
if grep -Eq '/gway-exec-[0-9a-f]{32}\.service(/|$)' /proc/self/cgroup; then
  echo 'Independent deployment operator required' >&2; exit 2
fi
source=$(mktemp -d /root/gway-receiver-profile.XXXXXXXX)
trap 'rm -rf -- "$source"' EXIT
GIT_TERMINAL_PROMPT=0 git clone --quiet --depth 1 --single-branch --branch main https://github.com/arthexis/gway-remote.git "$source"
[[ $(git -C "$source" rev-parse --verify HEAD) == "$revision" ]] || exit 4
/usr/bin/python3 -I -B "$source/scripts/reconcile-satellite-runtime-profile.py" "$phase" "$node" "$revision"
