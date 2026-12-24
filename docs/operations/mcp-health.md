# MCP health and recovery evidence

Watchtower's `gway-mcp-health-monitor.timer` runs independently of the MCP
process every minute. Its latest private sample is
`/var/lib/gway-mcp-monitor/latest.json`; a failed sample makes the systemd
oneshot fail and records fixed failure classes in the journal. The sample
checks gateway, OAuth and private bridge process state, gateway restart count,
and gateway/OAuth loopback HTTP status. It does not establish ChatGPT access.
A restart burst needs two samples and systemd may reset its restart counter.
The monitor also publishes a root-owned, world-readable projection containing
only schema, sample time, and `ok` or `failed` in
`/var/lib/gway-mcp-monitor-public/status.json`. A failure remains visible for
five minutes, so two slower external probes can observe a short failure. The
authenticated `node_list` response exposes only the fixed status; missing,
unsafe, or more than three-minute-old projections are `unknown`.

The activation playbook writes root-only diagnostic files in
`/var/lib/gway-mcp-deploy/receipts`. Each run has a random correlation ID and
separate `before` and `rollback` records. They contain allowlisted systemd
properties and an error class inferred from a bounded recent journal window,
never journal text, request parameters, credentials or peer configuration.
A healthy rollback requires successful restoration steps and both gateway and
OAuth loopback checks. An incomplete restoration is reported unhealthy even if
the listeners still answer. Neither result proves public authentication or a
federated provider works.

For a separate machine, `ansible/playbooks/mcp-external-monitor.yml` installs
an authenticated, read-only public `node_list` probe and timer. The playbook
requires an existing root-owned mode 0600 read-only OAuth credential file at
`/etc/gway-mcp-monitor/oauth.json`. It neither provisions nor copies
credentials. The observer rotates its own OAuth refresh token using a durable
pre-request marker. If the response or durable write is uncertain, it refuses
to replay the one-use refresh token and requires reprovisioning. A missing,
expired or revoked credential yields a failed observer status. The monitor
reports the parent credential as expiring seven days before its recorded expiry;
the parent must then be reprovisioned. Do not use the
private backend bearer as public authentication. The external observer's
systemd journal shows only a fixed status class; it does not log tokens, HTTP
responses, URLs or node data.

The unprivileged `gway-mcp-health-alert.timer` observes the external probe's
systemd result without accessing its OAuth file or calling MCP itself. It
also detects a disabled timer, a stuck check, or a stale result. Two distinct
failed checks generate a fixed LCD event and warning sound; ongoing failures
repeat no more than once every 15 minutes. Two distinct successful checks
produce one recovery event and sound. A pending check never counts as recovery.
The five-minute local failure hold can delay recovery notification even after
Watchtower's immediate health has returned. Existing sound mute settings are
respected. The alert is local to gway-001 and is not an off-host notification.

Use `systemctl --user status gway-mcp-health-alert.timer` and
`journalctl --user -u gway-mcp-health-alert.service` to inspect the alert
observer. `~/.local/libexec/gway-mcp-health-alert --test failure` and
`--test recovery` issue clearly labelled local LCD/sound test events without
changing health state; they refuse to overwrite an active real alert. These
commands exercise the output path but human observation is still needed to
prove the screen was readable and sound was heard.

The temporary exclusion of gway-004 from Watchtower's execution configuration
was reverted after the per-node isolation deployment. A configured pin does
not make the node eligible while its current inventory checks fail.

## Daily audit integration and bounded recovery (#114)

The existing external monitor additionally samples public MCP initialization,
list, catalog/scope, representative provider reads and execution preview every
15 minutes when healthy; failures are retried at the existing two-minute cadence.
The root-owned sanitized projection is `/var/lib/gway-mcp-external-health/status.json`.
An authenticated read failure includes a fixed `read_failure_stage` and, when
an HTTP error was received, `read_http_status`. If the gateway provided its
validated opaque ID, use `read_request_id` for a 401/403 rejection or
`read_incident_id` for a 502/503 incident to correlate the private gateway journal.
The projection never includes response bodies or exception text.
No OAuth credential is shared with AgentOps. The observer remains read-only.
Deploy the observer with `ansible-playbook -i localhost, -c local ansible/playbooks/mcp-external-monitor.yml --tags mcp_external_monitor` from the approved revision.

The separately reviewed fixed recovery runner supports one recipe only: restore
an enabled, stopped local MCP backend on 001, using the pinned existing runtime.
It cannot change auth, provision nodes, restart active services, run arbitrary
commands or deploy new code. It holds the host maintenance lock and verifies
local anonymous rejection; on failed verification it may stop only its own
still-current newly started invocation. Unknown outcomes remain unconfirmed.
The independent AgentOps controller must establish repeated public path failures
and a typed execution fault before admitting it. This does not prove that an
actual ChatGPT client session is unavailable. Novel faults require separate
reviewed recipes or an operator-controlled development handoff.

`ansible/playbooks/mcp-health-recovery.yml` publishes the root-owned runner and
SHA-bound policy with `recovery_enabled=false` by default. Do not enable it until
a separately approved synthetic execution identity and controlled acceptance
are available. Do not reuse the observer's read-only OAuth credential or widen
its grant. A subsequent runtime revision requires policy re-publication.

### Constrained execution probe (#738, implementation increment)

The purpose-exclusive `gway:health-probe` scope is distinct from all ordinary
read, execute, combined, feed and LCD grants. The registry has a dedicated
short-lived direct issuance API (maximum one hour); generic issuance, delegation
and OAuth pairing cannot issue it. No console provisioning or renewal workflow
is available yet. The HTTP server accepts this identity only under a separate
explicit `health_probe_enabled` constructor flag, default false; production
startup does not enable it. Never provision a general execute token instead.

The restricted ingress exposes only nonce execution, owned result and owned
fixed diagnostic. It validates exact arguments and selects the ordinary private
bridge if configured (no fallback on bridge rejection), otherwise the ordinary
pinned local execution adapter. The bridge rechecks exclusive scope, principal,
audience and arguments. The trusted relay transmits separate probe operations;
older node receivers reject them. The node reconstructs the fixed nonce command,
uses real worker admission, and returns a nonce-match boolean, never raw output.
A separate durable ledger in the existing execution database reserves probe IDs
against normal jobs/deployments, binds them to principal and host pin, limits one
in-flight and three attempts per 30 minutes, and never replays uncertain claims.
Uncertain jobs require reconciliation; they may block later probes rather than
silently free the slot. Bounded retained receipt storage fails closed at capacity.

Remaining before activation: reviewed console provisioning, stable renewable
service identity and protected root helper, typed failure/reconciliation across
all shared transport stages, AgentOps consumption of sanitized probe receipts,
independent alternate-repair-route evidence, isolated full-chain canary and
production rollout acceptance. The recovery policy remains disabled.

### Read-only service bearer (no browser pairing)

An external observer can opt into a dedicated expiring `gway:read` bearer
without OAuth pairing. From the trusted interactive Watchtower operator
console, issue it with `sudo gway-remote bearer issue --scope gway:read --days 30`.
On the observer node, run `sudo gway-remote bearer install-observer` in a trusted
interactive terminal and paste the bearer at the hidden prompt. Do not put it
on the command line, in chat, in shell history, or in CI logs. For a newly issued
30-day bearer, the command records 29 days by default. For a different lifetime,
set `--days` no higher than its remaining whole days. The managed monitor must
already be installed. The command sends the credential only through a private
stdin pipe to the installer, which verifies that the public gateway denies
execute scope and accepts an authenticated `node_list` before atomically
installing a root-owned mode 0600 credential. The next scheduled check picks
it up without restarting the timer.

The protected service-bearer file opts in. An invalid, unreadable or expired
file fails closed without attempting OAuth. Keep the old OAuth state unchanged;
it is used only when the bearer file is absent. Issue and install a new bearer
before expiry and revoke the replaced bearer after scheduled checks pass.
Service bearer mode verifies the public authenticated MCP read path, not
OAuth token issuance or refresh. It never provisions or modifies the
separate execution probe or any operator connector.

### Renewable probe rollout (#738)

After reviewed pinned deployment, a Watchtower console operator may issue a
purpose-exclusive renewable identity with `sudo gway-remote bearer issue-health-probe --days 30`.
Type the node confirmation. The parent ID is revocable using the existing
console revoke command; access tokens last at most one hour. Reserved-client
one-use refresh replay revokes the family. No normal grants or browser issuance.
Gateway opt-in `GWAY_MCP_HEALTH_PROBE_ENABLED=1` requires separate acceptance.
On gway-001 use `sudo /usr/local/libexec/gway-mcp-external-health --install-probe`
and paste JSON at the hidden prompt, never into chat, argv or logs. Existing
identity/pending state cannot be silently overwritten. For replacement revoke
old parent and reconcile or privately archive its pending receipt first.

The existing observer timer starts a separate root-sandboxed execution helper
without changing cadence. It checks the exclusive catalog, makes at most one
attempt per 15 minutes, and persists a pending nonce before dispatch. Uncertain
responses are reconciled by owned reads, never replayed. Lost claims with no
authoritative receipt require console reconciliation. Durable node purpose
markers prevent ordinary matching commands from being accepted as probe jobs.
The public projection contains fixed categories, timestamp and typed stage.
Independent cloud repair-route evidence is required separately; the node helper
always reports that evidence as unverified. Recovery remains disabled.

### Preferred one-command provisioning

Once the pinned Watchtower and node rollout and tagged observer convergence
are verified, run `sudo gway-remote probe-provision gway-001` at the trusted
Watchtower console and type the node name. The fixed private operation uses
existing pinned SSH host identity, verifies current enrollment, and transfers
only the purpose-exclusive credential via stdin. The node writes the state
under its root-owned observer directory. No credentials appear in the command
line or console receipt. Repeat invocation checks the existing parent rather
than replacing it. Lost acknowledgments are reconciled with node status;
unverified delivery revokes the newly issued parent. A revoked/uncertain
existing identity requires explicit console reconciliation. This command does
not enable the ingress or recovery policy. It reports live probe acceptance
as pending; perform separate controlled acceptance afterward. The existing
read-only observer and all operator grants are unchanged.


## Provider deadlines over SSH

Use `gway_remote/mcp_provider_deadlines.py` to review an exception for a specific
read tool on the pinned SSH route. The policy validates the provider and SSH
budgets together. Keep time for SSH setup and cleanup and for forwarding within
the public proxy timeout. HTTPS, unlisted operations, and existing operation
authorization use their own paths. A policy change takes effect through the
normal backend deployment to the gateway and relay.

On the node, inspect `gway_provider_relay` journal records. A warning with
`category=provider_timeout` includes the operation, relay request ID, elapsed
milliseconds, and the provider phase when known. Group repeated warnings by
operation and phase before extending a budget. An SSH exit alone does not
establish a provider timeout. Match it to the node using the relay request ID
from the gateway's rejection record. If warnings persist after an extension,
inspect the failing phase before raising the deadline again.

The selected routes return HTTP 503 when the relay reports a provider timeout
with the matching node and request ID. The policy does not retry a call.

### Arthexis service activation on ABB (#998)

A successful node discovery does not imply every installed provider is healthy.
An exact, authenticated ABB Arthexis discovery entry reporting
`provider_unavailable` or `provider_timeout` is classified as HTTP 503 for
explicitly addressed, reviewed tools after the ordinary scope check. Missing,
unknown, invalid or denied declarations do not become routes; the reviewed
scope table is used only to classify the failure, not to authorize work.

On an admitted ABB owner RPC, an exact request-ID/node-bound relay reply for
those two error codes also yields HTTP 503. The gateway records
`gway_mcp_federation_failure` with the incident ID and relay request ID; the
node records `gway_provider_relay` without credentials or arguments. Raw
SSH exits and permission/policy failures retain their existing rejection
semantics. Never interpret either 503 or a lost SSH response as proof that a
write did not run: reconcile canonical application receipts before proceeding.
No automatic retries, failover, stale routing or additional authority.

### SSH delivery evidence across Watchtower activation (#1114)

On 2026-12-16 the gateway reported SSH exit 255 at 20:12:49 UTC for
relay request `f3822db2a15961c9b3240ab55f169fb4`. A bounded reinspection
of the node journal (receipt `191b1ff5fd08a1d5c96bc8c93138f957`) established
`received` at 20:12:46.068 UTC and `returned` at 20:13:00.538 UTC, both
on node PID 2286177. The provider apparently outlived the gateway failure;
the historical cross-host clock offset is not independently established.
The latter receipt precedes serialization and stdout flush. Successful
provider return does not establish whether a reply reached the local SSH
client or what caused the exit. The accessible node journal contained no
matching SSH session events; that is not proof that no such events occurred.
Deployment run 49892440437 confirms gateway restart tasks; buffered workflow
timestamps are not per-process termination evidence. The gateway unit has
no explicit in-flight provider drain at restart; a process/SSH teardown is
plausible, not proven by these records.

For the three reviewed deadline routes, the gateway now emits
`gway_provider_ssh` with the relay request ID, node, static operation,
gateway PID and elapsed time. Join these records to the existing HTTP
rejection/incident ID and the node's `gway_provider_relay` journal.

- `ssh_start` precedes invocation; it is not proof of dispatch. If no
  terminal gateway record exists, correlate the gateway PID with the unit
  lifecycle and node receipts. Missing records alone prove nothing.
- Node `returned` means the provider returned. `reply_flushed` confirms
  local stdout flush, not reception at Watchtower. `reply_encode_failed`
  and `reply_write_failed` identify failures at that boundary.
- `ssh_reply_verified` means the zero-exit reply passed the existing
  node/ID check. `ssh_exit` records the actual exit status and only fixed
  reply-state and SSH-hint categories, never stdout, stderr or RPC data.
- Exit 255 plus a complete, bounded, exact node/request-ID-matching result
  or reviewed timeout envelope (without a contradictory denial hint) yields
  HTTP 503 with `ssh_reply_exit` in the private incident log. The result is
  **not** returned because SSH failed. Other exits, empty, malformed,
  oversized, duplicate-key, mismatched or incomplete replies and
  authentication/host-key hints remain fail-closed as before.
- SSH hints (host key, authentication, connection setup/loss, unclassified)
  are advisory only; remote stderr can imitate client diagnostics. Verify
  genuine authentication/host-key denial or a process termination using
  independent SSH/systemd evidence. Do not infer dispatch state from a hint.

No change to enrollment, authorized operations, deadlines, SSH pinning, or
retry policy. An uncertain write must be reconciled through its existing
canonical application receipt, never blindly replayed. During a separately
authorized ordinary rollout, capture bounded read-only probes before/during/
after activation; correlate the safe IDs and gateway PID with the node flush
and service lifecycle. Do not induce production failures or interpret a
successful sample as reproduction of the historical exit.
