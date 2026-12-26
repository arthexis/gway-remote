# Production cutover

Upgrade destinations and Watchtower in either order. Each destination
cuts its own pending requests during installation. Active checkout writes
remain protected locally. Watchtower never grants old dispatch requests.
It may acknowledge a terminal release only with the original token.

For a node with old records, an empty decision batch on the pinned route
asks whether the local cut completed. Only explicit confirmation from that
node and epoch removes its rows. Silence, an empty snapshot and a lost
reply never count. No new dispatch depends on cleanup. Retired rows do
not block gateway updates. Live account effects remain in
the same database across gateway replacement. The gateway checks active
identities, membership and account exclusion before carrying them forward.
A missing or malformed active authorization fails closed. The new process
can settle a pending withdrawal using the original token. It cannot initiate
a second read on that account during the transition.

Old binaries requiring central grants cannot start new coordinated work
until locally upgraded. An older destination may finish an already
authorized scoped probe. Its pinned node, live issue identity, account,
probe and expiry must match the existing delegation. This lookup cannot
create or extend dispatch authority. A supplied but mismatched identity
always fails. An older relay cannot validate a new local-only acceptance.
An unsupported message fails closed. Never infer permission from a timeout.
Only the isolated synthetic canary uses issue-grant exchanges.

The authenticated relay still checks node, epoch and the exact delegated
quota scope. A pre-read withdrawal closes only its own account-probe token,
even when the initial response was lost. Running or uncertain account reads
keep their existing protection. No global lock is acquired for this change.

## Historical dispatch protocol

# Native Watchtower AgentOps coordination (#126)

The protected GitHub ref alternative is abandoned: private branch protection
requires a paid GitHub plan and existing node credentials have different
repository access. Watchtower is the only durable reservation authority.

## Protocol
Nodes persist private intents before any systemd launch or direct/audit
acceptance. Watchtower polls them with the existing pinned, enrollment-checked
SSH forced-command transport. Two internal verbs, agentops_coordination_snapshot
and agentops_coordination_apply, are available only on the trusted relay; they
are not MCP tools, HTTP routes or general execution grants. Only the exact
registered immutable AgentOps release is invoked with the fixed
coordination-exchange subcommand. Payloads contain an epoch and bounded
repo/identity hashes, reservation token and state. The transport derives
node identity; a request cannot select a path, executable or shell.

The dedicated SQLite ledger uses BEGIN IMMEDIATE and a primary key on each
frozen invocation identity, retains identities forever within a bounded
100000-row capacity (fail closed at capacity), and commits grants before
responding. Exact owner, token, repo and identity must match for release.
No lease expiry, automatic release after downtime, or reset. A lost
acknowledgement is reconciled with the same local durable intent. A finished
worker records a terminal intent only after durable local evidence; central
release occurs on the next authenticated poll. Unknown worker outcomes keep
the fence. Historical hashes must be seeded before real admission.

## Rollout (disabled by default)
1. Confirm exact reviewed revisions and CI. Enumerate every AgentOps-capable
   node, quiesce its existing workers/schedules and verify no older active
   receiver, provider, worker or scheduler can bypass the gate.
2. Install exact new node receiver and AgentOps release on each enrolled
   member via reviewed deployment recipes. Do not alter credentials, WireGuard,
   OAuth or Android. Confirm manifests and node identity.
3. Run isolated synthetic acceptance before activation. On each node, use
   a root-owned /etc/gway-agent-ops/coordination-canary.json
   with schema 1, same 32-hex epoch, members list, general_pickup_accepted
   false. Its separate owner-private coordination-canary mailbox cannot be
   used by a real worker. Test with an isolated Watchtower Ledger path
   under the existing gateway-owned private state directory (never the
   operational DB), same epoch and pinned transport. Compare two distinct new synthetic intents in the same repository (both
   granted), and two claims on the identical invocation (exactly one grant),
   foreign release denial, exact terminal release and replay denial. No Codex launch.
4. Reconcile all existing dispatch journals at cutover (the reviewed private
   92-hash snapshot is a baseline, not a fresh quiescence proof). Root-owned
   /etc/gway-mcp/agentops-coordination.json has schema 1, epoch and members;
   root-owned /etc/gway-mcp/agentops-coordination-seed.json has those same
   fields plus history (normalized unique SHA-256 identities). Initialize
   once as the existing gway-mcp-gateway service identity using the immutable
   runtime launcher agentops_coordination --initialize. Existing DB is never
   overwritten. Back up and retain the epoch and history.
5. Stage disabled private timer with watchtower-agentops-coordination.yml,
   then test one tick under its existing gateway account. No public service.
   Install matching root-managed /etc/gway-agent-ops/coordination.json node configuration only on all reviewed
   members while quiesced, with general_pickup_accepted=false. Enable the
   private timer only after controlled acceptance; verify real periodic
   progression. No general pickup activation in this change.

Node config absence is legacy/manual compatibility prior to cutover, not
distributed exclusion. Do not claim global protection while any member is
legacy or the authority is uninitialized. Existing configured nodes refuse
admission if the mailbox config is removed; existing granted work remains
fenced by the persistent central ledger. Never restore an older coordinator
snapshot or reuse epochs after data loss without reconciling every node.

## Identity-only migration
The first validated resolve transaction removes the legacy active_repo index
without deleting any grant, token, identity or historical row. No epoch reset.
Separate identities no longer contend globally merely for sharing a repo.
Keep local workspace locks until invocation-specific workspaces are accepted.
Review both coordinated changes before deployment; do not initialize or restore
an old snapshot. If rollback is necessary, quiesce and reconcile all claims;
never recreate a unique repository index while multiple claims coexist.


## External repository claim protocol (staged)

The existing wire shape remains unchanged for issue claims. External writers
use the same repository hash and a domain-separated invocation identity,
with the additional field kind=external_repository. Old peers reject this
shape rather than accidentally granting an ordinary issue reservation.
The central ledger adds a kind column transactionally, retaining historic
identities. New external acquisition is disabled unless the root-managed
configuration explicitly sets external_repository_leases=true. Existing
external claims remain fenced and can settle even if the flag is disabled.

An external claim contends with every active claim for that repository;
ordinary issue claims contend with external claims, but continue to coexist
with other issue claims as before. No central TTL or forced takeover.
Only exact node, epoch, identity, kind, repository and token can release.
Repeated and delayed requests cannot resurrect a released identity.

Do not enable until the node adapter and all writer entrypoints are migrated
and tested on the isolated canary. Never downgrade a ledger with external
claims to an unaware authority. No rollout in this change.


## Account-scoped quota recovery probes (staged)
A quota_probe kind reuses the authenticated snapshot/apply transport. The
repo field is a domain-separated opaque account partition, not a repository.
A separate table and partial unique index enforce one active probe per
account across nodes. Exact terminal evidence carries only eligible, denied
or unknown; it releases the probe and establishes a central minimum delay
(60, 300 or 120 seconds respectively). No percentages, account IDs, tokens
from Codex, or conversation data are transmitted. An interrupted/unreachable
owner remains fenced indefinitely, not until a TTL. Replays cannot extend a
cooldown or resurrect a retired identity. Eligibility is not a resume grant.
New grants require quota_probe_coordination=true in the root configuration;
default false, no config rollout in this change. Issue and repository grants
remain independent. Never downgrade while quota coordination is enabled.


## P3.5c: private, exact producer receipt delegations

An optional root-owned mode-0600 `/etc/gway-mcp/agentops-producer-receipts.json`
contains schema=1, exact coordination epoch, and at most four grants. No file
means disabled. Each grant has source (enrolled AgentOps member), target
(pinned producer node), watch_id, principal (existing verified owner ID
explicitly delegated by the operator), spec (exact immutable watch arguments)
and expires_at (offset-aware timestamp). Render grants additionally have
render_key; derived principal/key job ID must equal spec.job_id. The spec
is the existing await-ansible or await-render specification, including the
authorized repository. Operator delegation is explicit per watch, not an
automatic principal inference or credential; never populate it from agent
arguments or grant broad principal access.

Only the private coordination tick polls these grants. Source is queried
over the fixed authenticated SSH relay and must attest the exact active
watch and original retained claim. Then Ansible status is read through the
existing owned deployment ledger and pinned status-only operation (no
notification or dispatch); Aeon Score status through existing owner-bound
read RPC with delegated principal and immutable MIDI digest. Terminal
results alone are returned to the source; no principal, key, logs, paths or
bearer. Epoch, source, watch, digest, spec, owner and producer identity must
match. Missing/uncertain/expired or unavailable receipts do not wake work.
No arbitrary shell, new OAuth credentials, permissions changes or config
installation. This is a staged integration requiring a coordinated rollout
and explicit root delegation. Limit four watches per tick.

### Exact-invocation quota probe grants (disabled by default)

With the general quota gate still false, the root-managed Watchtower
coordination configuration may contain `quota_probe_scopes` (at most 16).
Only a pending probe on the pinned node channel may carry issue_identity.
AgentOps checks its local acceptance, watch, producer receipt, account and
live policy before attesting that identity and again before the read.
The relay compares the identity against the exact unexpired configured
scope. A missing identity requires the original live authorization described above. A scoped probe remains scoped
even if general probing is enabled. Drain outstanding account effects
before changing versions. A missing or outdated peer fails closed.

Each entry pins `node`, `issue_identity`, `account_partition`,
`probe_identity` (existing wire hashes), and UTC `expires_at`.
The current ledger epoch is implicit in its validated configuration.
Only a new probe matching all three wire identities on the pinned node can be granted before expiry.
The existing account exclusivity, cooldown, token, replay and release
checks remain authoritative. Expiry/revocation never releases or replays
an existing grant; exact terminal settlement remains possible.
No new transport verbs, public routes or general pickup.
Provisioning requires separately approved matching node and Watchtower
configuration; do not activate this in the existing mailbox-only canary.

## Issue-scoped execution claims (staged, off by default)

An upgraded AgentOps mailbox may include an `issue_key` on issue entries.
This is a domain-separated hash of the case-normalized repository and issue
number, independent of submission timestamp and node. Active scoped claims
on different issues in one repository coexist. The same issue, an active
unscoped claim in that repository, or a repository-wide writer conflicts with
a scoped claim. Old rows retain their existing identity; an unscoped entry
may not interleave with a scoped claim in its repository during transition.
Release still requires the exact invocation, owner, token, and issue key.

Deploy compatible Watchtower and node binaries before considering activation.
Keep the node flag disabled on production. Before changing the flag or rolling
back either component, quiesce admission and reconcile all scoped work,
including suspended work. Never downgrade a ledger with scoped claims still
active. No live ledger migration or configuration change is part of this PR.
