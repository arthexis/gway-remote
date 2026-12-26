# AgentOps deployment: compare with the existing appliance pattern

| Responsibility | CSMS | AgentOps under #903 |
| --- | --- | --- |
| Admission and locking | GWay Remote's appliance runner checks the exact approved SHA and uses the appliance lock | Reuse those checks and the same lock; do not add an independent installer |
| Installation | The repository's deploy.sh performs staging, checks and cutover | The AgentOps owner's deploy.sh already stages, verifies and atomically swaps current/previous; GWay Remote delegates to it |
| Installed evidence | Verify the active service release separately from the source checkout | Verify current, the installed CLI, and the MCP executable all resolve to the same approved release |
| Automatic admission precedent | OCPP Simulator checks exact upstream main push CI on GWay Remote's registered 001 runner | Reuse the exact-main, green-CI and supersession pattern, with appliance lock and per-revision deduplication |
| Runtime acceptance | Health after service cutover, with rollback to last known good | A new read-only AgentOps MCP response must prove the active revision; an executable or CLI version alone is insufficient |
| Timing | Separate deployment duration and the cutover/recovery window | Keep the same two measurements; an unmeasured MCP interruption remains unknown |

Do not use a developer checkout as runtime evidence. The provider manifest and
CLI launch policy resolve through the owner-managed current release.
The AgentOps stdio path in GWay Remote opens a process per invocation. Verify
that the first new invocation uses the new release and distinguish that from
in-flight work on the previous release or a longer-lived AgentOps execution
session. Do not restart the node or other MCP providers to manufacture
a recovery interval.

Installer/path evidence is not canary acceptance. Keep automatic admission off
until the owner lifecycle and live health check are wired into the same
locked operation, including a tested restoration on failed health and a
structured receipt for success, failure, and unknown interruption.

The read-only AgentOps admission check requires both the canonical merged-PR
CI approval and the latest successful AgentOps Python workflow for the same
main commit. It rechecks main after evaluating CI and returns superseded if
it moved. The caller still owns locking, deduplication and post-install
acceptance. The check does not schedule or invoke an installation.

The installer adapter shares the appliance attempt ledger and lock with manual
deployment. It delegates only to the canonical AgentOps installer and rechecks
upstream main after preparing its exact checkout. Before a trigger may use
this adapter, supply the real MCP acceptance transaction: matching live
revision on success, structured failure and restoration on failed health.

The automatic installer requests `--verify-live-mcp` from the owner wrapper.
Before committing publication, the existing manifest playbook opens a fresh
stdio process from the newly published executable as its non-root owner,
checks its protocol handshake, the full SHA of its installed package, and a
read-only ping. A failed check restores the prior manifest inside Ansible and
the owner installer then restores its activation links while still locked.
The adapter accepts only an exact `live_mcp_sha` in the successful owner
receipt. This does not yet measure Watchtower end-to-end downtime or enable an
automatic trigger.

### CI event and latency evidence

The AgentOps sender is a separate least-scope post-CI job: green push to the
exact AgentOps main workflow, no checkout or artifacts, and a fixed dispatch
to GWay Remote's existing Appliance Deploy. The receiving job accepts
`agentops_ci_sha` only for AgentOps on 001, from the already admitted owner
identity, on GWay Remote main and with the reviewed opt-in. It independently
rechecks current AgentOps main and the latest matching CI, then runs the
canonical adapter under the shared appliance lock. Manual dispatch is unchanged.

The sender and receiver require `GWAY_AGENTOPS_AUTO_DEPLOY=1` in their own
repositories. Keep both unset until the destination receives an isolated
authorized event and capability of the existing owner dispatch credential is
confirmed. The source uses `GWAY_REMOTE_DISPATCH_TOKEN` only if approved and
available there; AgentOps' repository-scoped token cannot dispatch GWay
Remote. Do not copy a broad token merely to enable the feature.

For the latency investigation, set `GWAY_MCP_ROUTE_TIMING=1` only for a
controlled Watchtower benchmark, then unset it. The journal event
`gway_mcp_directed_timing` separates discovery (including its transport) from
forwarding (including the backend call). It excludes node labels, caller,
tool, RPC ID, and arguments, and a skipped phase is null, not zero. Neither
metric measures raw SSH RTT or implies a latency improvement. Compare
against the same end-to-end test with concurrency 1/2/4/8.

### Diagnose a manual 001 preflight before handoff

For an authorized, exact-revision AgentOps operation, retain the request ID
and both output streams. After verifying the node, health, lock metadata,
CI and approval, use this POSIX shell guard in the same process immediately
before the existing official command. This fragment ends before dispatch.
It neither acquires the deployment locks nor replaces any installer checks.
Keep tracing off. Only fixed stage and result labels belong in the report.

```sh
set -eu
deny() { printf 'preflight=%s result=%s\n' "$1" "$2" >&2; exit 1; }
empty_check() {
    stage=$1
    shift
    rows=$("$@" 2>/dev/null) || deny "$stage" unreadable
    test -z "$rows" || deny "$stage" busy
}
test "$(hostname -s)" = gway-001 || deny hostname mismatch
test "$(id -un)" = arthe || deny owner mismatch
uid=$(id -u) || deny uid unreadable
export XDG_RUNTIME_DIR="/run/user/$uid"
export DBUS_SESSION_BUS_ADDRESS="unix:path=$XDG_RUNTIME_DIR/bus"
check_marker() {
    python3 -IB -c 'import os,sys
try: os.lstat(sys.argv[1])
except FileNotFoundError: sys.exit(0)
except OSError: sys.exit(2)
sys.exit(1)' "$HOME/.local/state/$2" 2>/dev/null || {
        case $? in
            1) deny "$1" present ;;
            *) deny "$1" unreadable ;;
        esac
    }
}
check_marker reservation gway-box-owner-reservation/active.json
check_marker maintenance maintenance.uncertain
empty_check backup systemctl list-units --no-legend --state=active,activating,deactivating '*gway-box*'
empty_check user_jobs systemctl --user list-jobs --no-legend
empty_check system_jobs systemctl list-jobs --no-legend
names=$(ps -eo comm=) || deny processes unreadable
test -n "$names" || deny processes unreadable
if printf '%s\n' "$names" | grep -Eiq 'runner.worker|ansible|backup|gway-box|deploy|^git$|rsync|codex|^agent$'; then
    deny processes busy
else
    test "$?" = 1 || deny processes unreadable
fi
"$HOME/.local/share/gway-agent-ops/current/bin/python" -IB -c \
    'from gway_agent_ops.release_policy import require_idle; require_idle()' \
    >/dev/null 2>&1 || deny owner_idle unverified
printf 'preflight=complete\n' >&2
```

A failed query must stop admission even if it produced empty stdout.
A busy result is a snapshot. Never attribute a refusal to a nearby service
event alone. A complete preflight only proves that the wrapper reached
handoff. The operator lock acquisition message precedes the manual main
and CI queries. The AgentOps entry in the appliance attempt journal is
written before invoking the installer. Compare its revision, timestamp
and status with the active revision and staging evidence. Preserve the
journal, including failed and started attempts. If the exit stage or effects
remain ambiguous, stop and reconcile before any further dispatch.
