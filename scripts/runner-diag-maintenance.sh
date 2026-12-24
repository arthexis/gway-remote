#!/usr/bin/env bash
# Explicit owner maintenance only; never invoked by the backend installer.
set -euo pipefail
here="$(cd "$(dirname "$0")/.." && pwd -P)"
unit=actions.runner.arthexis-gway-remote.gway-001.service
guard=gway-runner-diagnostics.service
mount_unit='home-arthe-actions\x2drunner-_diag.mount'
diag=/home/arthe/actions-runner/_diag
mode=${1:-plan}
case "$mode" in plan) [[ $# -le 1 ]] ;; apply|rollback) [[ $# == 2 && "$2" == --idle-verified ]] ;; *) exit 2 ;; esac
[[ $(hostname -s) == gway-001 && $(id -u arthe) == 1000 && $(id -g arthe) == 1000 ]]
[[ $(systemctl show "$unit" -p User --value) == arthe ]]
[[ -d "$diag" && ! -L "$diag" && $(stat -c %u:%g "$diag") == 1000:1000 ]]
src=("$here/deploy/runner-diagnostics/$mount_unit" "$here/deploy/runner-diagnostics/$guard" "$here/deploy/runner-diagnostics/90-gway-ram-diagnostics.conf" "$here/scripts/runner-diag-guard.py")
dst=("/etc/systemd/system/$mount_unit" "/etc/systemd/system/$guard" "/etc/systemd/system/$unit.d/90-gway-ram-diagnostics.conf" /usr/local/libexec/gway-runner-diag-guard.py)
present=0
for i in "${!dst[@]}"; do
  f=${dst[i]}
  if [[ -e "$f" || -L "$f" ]]; then
    [[ -f "$f" && ! -L "$f" && $(stat -c %u:%g "$f") == 0:0 ]]
    cmp -s "${src[i]}" "$f" || { echo "Unrecognized existing runner diagnostics configuration" >&2; exit 3; }
    ((present+=1))
  fi
done
mounted=$(findmnt -n -M "$diag" -o FSTYPE || true)
echo "runner_diag mode=$mode configured_files=$present mount=${mounted:-none}"
if pgrep -x Runner.Worker >/dev/null; then echo runner_busy; else echo runner_no_worker; fi
[[ "$mode" != plan ]] || exit 0
[[ $(id -u) == 0 ]] || exit 2
# Do not touch a runner that is already executing a job, even with the
# external preflight receipt. The operator must also confirm GitHub idle and
# empty queued jobs immediately before calling.
idle() { ! pgrep -x Runner.Worker >/dev/null; }
verify() {
    [[ $(findmnt -n -M "$diag" -o FSTYPE) == tmpfs ]] || return 4
    [[ $(df -B1 --output=size "$diag" | tail -1 | tr -d " ") == 134217728 ]] || return 4
    findmnt -n -M "$diag" -o OPTIONS | tr , '\n' | grep -qx noswap || return 4
    systemctl is-active --quiet "$guard" || return 4
    systemctl is-active --quiet "$unit" || return 4
    # Verify the live Listener actually inherited only these expected controls,
    # without displaying its environment (which may contain secrets).
    /usr/bin/python3 -c '
import os, subprocess
pids = subprocess.check_output(["pgrep", "-x", "Runner.Listener"], text=True).split()
if len(pids) != 1: raise SystemExit(4)
env = dict(x.split(b"=", 1) for x in open("/proc/"+pids[0]+"/environ", "rb").read().split(b"\0") if b"=" in x)
for key, value in ((b"RUNNER_LOGSIZE", b"4"), (b"WORKER_LOGSIZE", b"4"), (b"RUNNER_LOGRETENTION", b"1"), (b"WORKER_LOGRETENTION", b"1")):
    if env.get(key) != value: raise SystemExit(4)
'
}
if [[ "$mode" == apply && "$present" == 4 && "$mounted" == tmpfs ]]; then
    verify
    echo RUNNER_DIAGNOSTICS_ALREADY_VERIFIED
    exit 0
fi
if [[ "$mode" == rollback && "$present" == 0 && -z "$mounted" ]]; then
    systemctl is-active --quiet "$unit"
    echo RUNNER_DIAGNOSTICS_ALREADY_ROLLED_BACK
    exit 0
fi
# Mixed files or unexpected mounts are never guessed at.
if [[ "$mode" == apply ]]; then
    [[ "$present" == 0 && -z "$mounted" ]]
    [[ $(awk '/^MemAvailable:/ {print $2}' /proc/meminfo) -ge 786432 ]]
else
    [[ "$present" == 4 && "$mounted" == tmpfs ]]
fi
systemctl is-active --quiet "$unit"
idle || { echo "Runner is executing a job; defer" >&2; exit 3; }
restore() {
    # Do not stop a job accepted after startup, and do not blindly remove a
    # failed mount. The disk history beneath _diag has never been deleted.
    if ! idle; then echo "Runner started a job; explicit recovery required" >&2; return 4; fi
    systemctl stop "$unit" || return 4
    systemctl stop "$guard" || true
    systemctl disable "$mount_unit" || true
    if findmnt -n -M "$diag" >/dev/null; then
        systemctl stop "$mount_unit" || return 4
        if findmnt -n -M "$diag" >/dev/null; then return 4; fi
    fi
    for i in "${!dst[@]}"; do
        f=${dst[i]}
        if [[ -e "$f" || -L "$f" ]]; then
            [[ -f "$f" && ! -L "$f" && $(stat -c %u:%g "$f") == 0:0 ]] && cmp -s "${src[i]}" "$f" || return 4
            rm -- "$f"
        fi
    done
    systemctl daemon-reload || return 4
    systemctl start "$unit" || return 4
    systemctl is-active --quiet "$unit"
}
if [[ "$mode" == rollback ]]; then
    restore
    echo RUNNER_DIAGNOSTICS_ROLLED_BACK
    exit 0
fi
# Recover only files created by this action. Existing contents of the
# diagnostics directory remain below the new mount, untouched.
systemctl stop "$unit"
trap 'rc=$?; trap - ERR; restore || { echo "Runner diagnostics recovery required" >&2; exit 4; }; exit "$rc"' ERR
for i in "${!dst[@]}"; do
    f=${dst[i]}
    [[ ! -e "$f" && ! -L "$f" ]]
    parent=$(dirname "$f")
    if [[ ! -d "$parent" ]]; then install -d -m 0755 -o root -g root "$parent"; fi
    [[ ! -L "$parent" && $(stat -c %u "$parent") == 0 ]]
    install -m 0644 -o root -g root "${src[i]}" "$f"
done
systemctl daemon-reload
systemctl enable --now "$mount_unit"
[[ $(findmnt -n -M "$diag" -o FSTYPE) == tmpfs ]]
systemctl start "$guard"
systemctl start "$unit"
for attempt in 1 2 3 4 5; do
    if verify; then break; fi
    sleep 2
done
verify
trap - ERR
echo RUNNER_DIAGNOSTICS_RAM_VERIFIED
