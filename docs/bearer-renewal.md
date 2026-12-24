# Bastion-gated bearer renewal

`gway-remote bearer-renewal run` checks the identities listed in the private
`~/.config/gway-remote/bearer-renewal.toml` file. Use the example in
`docs/examples/bearer-renewal.toml` as a template and set mode 0600. Omit an
identity's table to leave it unmanaged. The file contains policy, never tokens.
The execute recipient must match the configured primary notification recipient.

The existing `gway-bearer-renewal.service` and timer can use the unit files in
`deploy/systemd/user/`. The timer checks every 15 minutes. A missing Bastion key
is a deferred success, not an error. The check must see the verified key and
then establish the existing pinned SSH route; key presence alone is not SSH
success. `gway-remote bearer-renewal run --config PATH` triggers the same check
manually. By default, identities rotate only inside their configured renewal
windows. To renew a single configured identity immediately, use for example
`gway-remote bearer-renewal run --identity probe --force`; other names are
`execute`, `observer`, `feed:NODE` and `lcd:ORIGIN`. Force never bypasses an
uncertain receipt or identity-binding checks. Each configured identity is
checked independently; a blocked identity does not prevent other checks.

* Execute retains the existing private state and waiting-for-reconnect behavior.
  After single-owner migration the legacy policy stops. The owner may explicitly
  set `operator = true` in the existing private `[execute]` policy after a
  separately authorized operator issuance and state reconciliation. The current
  private credential must already be an active unified operator parent; the
  replacement must have the same stable principal. No legacy credential or
  scheduler is silently elevated. Use the existing pinned SSH and sudo route;
  if it does not admit the new command, report a blocker, never add a grant.
  The operator must reconnect; mail acceptance is not proof of reconnection.
* Observer issuance occurs under the Watchtower auth identity, with private
  pinned delivery to the node. Its installer checks execution-scope denial and
  authenticated read before atomically changing the local file.
* Probe renewal compares the current parent, accepts a ready or uncertain refresh state but requires no pending claim, and preserves the former parent. The new observer
  result must be checked separately: a verified installation is not a live
  execution receipt. Its previous parent is retained until expiry.
* Feed renewal preserves the exact source policy and principal. It extends an
  active producer parent if needed, delivers a verified new child, and revokes
  the previous child only after a correlated delivery acknowledgement.
* LCD/Sound preserves each origin's exact policy, adds a distinct replacement
  principal, verifies an authenticated status request from that origin, and
  atomically replaces that source's private file. The previous principal and
  grant are retained until expiry; monitor grant capacity and retire expired
  grants separately after reviewing their source history.

The coordinator stores a private state file before each remote operation. If an
issuance or delivery becomes uncertain, that identity remains blocked on future
runs; do not delete the state file or reissue blindly. Reconcile both the
Watchtower registry/grant and the node's current identity and receipts, then
archive the state privately under an operator-reviewed recovery procedure.
The markers never contain credentials. Existing execute states (`issuing`,
`sending`, `waiting`) retain their existing semantics.

Rollout requires reviewed, matching gway-remote code on Watchtower and gway-001,
including the installed root-owned `/usr/local/libexec/gway-mcp-external-health`
from the same revision. Check the target source route and grant before enabling
its TOML entry; no unrelated accounts or scopes should be added. Stage and
validate the configuration before replacing the existing user units. Retain
copies of the previous units and preserve the existing execute state directory.
A successful scheduler run or deployment is not proof of a live renewal: report
individual correlated receipts, the monitor's next sampled result, and physical
LCD/audio acceptance separately where applicable.

### Probe diagnostics and reconciliation

`gway-remote bearer-renewal status --identity probe` prints a bounded JSON
summary of coordinator state, optional dispatch stage, time and failure reason,
node configuration,
pending claim, refresh readiness, Watchtower parent validity and the latest
local execution monitor result. Unknown or unreachable evidence is reported as
unavailable; it is never treated as a success. The Watchtower and node must
have the matching release for remote status. This command does not provision.
The execution status is a recent monitor observation, not proof that an
uncertain earlier issuance succeeded or that alternate routes are healthy.

After reviewing that evidence and the original issuance history, an operator
can run `gway-remote bearer-renewal reconcile --identity probe`. It holds the
coordinator lock, checks for a configured idle ready identity with a valid
parent and a recent successful execution observation, and privately archives
an uncertain marker and a sanitized receipt. Any missing check preserves the
marker. It does not reissue, revoke, delete a pending execution claim, or prove
what happened during the original operation. Investigate unknown or orphaned
Watchtower issuances separately; retained parents expire according to policy.
Older markers may lack a stage, timestamp or failure reason. Failure reasons
are fixed labels such as `timeout` and `unverified_receipt`. The journal and
status omit raw console output. An uncertain attempt still requires reconciliation.

### Retiring an unresolved execution receipt

The execution monitor's pending claim is separate from the renewal marker.
For an explicitly approved recovery, pass the exact private pending-claim JSON
from the node to the Watchtower runtime's operator command on standard input:

```sh
sudo -n -H -u gway-mcp-gateway /usr/bin/python3 -B -I \
  /opt/gway-mcp/current/run.py probe_recovery --confirm-unknown
```

The command requires the original principal and pinned host binding, an
unresolved claim older than the probe rate-limit window, prior missing-receipt
or remote-rejection evidence, and a fresh matching missing response. It records `unknown` and an
audit row in the same transaction, retaining the original request ID and
failure stage. Run it only after reviewing the original evidence. Do not
print or pass the private claim fields as command-line arguments.

The monitor observes the terminal outcome through its ordinary authenticated
result check and can submit a fresh request on a later scheduled check.
Verify that fresh request independently before reconciling renewal.

### Read-only incident triage (#991)

Run `gway-remote bearer-renewal status` to inspect every configured identity.
Use `status --identity execute`, `status --identity observer`, `status --identity feed:NODE`
or `status --identity lcd:ORIGIN` to narrow the report. The existing
`status --identity probe` evidence format is unchanged. Exit zero means
the report was generated. Inspect the state and action for each identity.

* An uncertain marker always calls for issuance review, even when current
  health looks good. Status never issues, sends, removes or archives anything.
* Execute uses the existing read-only parent lookup. A waiting replacement
  requires a matching operator principal and a live link. A mismatched policy
  is reported separately from unavailable transport. No policy is changed.
* Probe evidence combines the private coordinator record, node readiness,
  authoritative parent validity and recent execution health. These observations
  cannot establish the outcome of a lost one-use operation.
* Feed, LCD and observer results describe the last local receipt only. New
  completion records carry their identity. Earlier two-field records are
  labeled legacy_path. Missing, malformed or mismatched completion evidence
  must never be interpreted as proof of a successful delivery.

The scheduled run can retry only its pinned SSH connectivity check once
on a timeout or exit 255, within the original 20-second budget. There is
no automatic replay of an issuance, installation, message or refresh.
A failed preflight defers work to the next timer cycle.
