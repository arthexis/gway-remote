# MCP node deployment and read-only workspace inspection

This document describes the **integration branch** contract, not a completed
production rollout. The existing MCP names `node_deploy_preview`,
`node_deploy`, `node_deploy_status` and `workspace_inspect` remain stable.

## Repository-neutral source selection (#1396, block 1)

The reusable read-only source resolver is independent of application aliases
and the deployment inventory. It receives an existing authenticated GitHub
read client, accepts a canonical GitHub owner/name, and returns repository ID,
resolved ref and exact commit SHA. It never contacts a supplied URL, checks out
a repository, registers a provider or starts a worker. A successful lookup is
not admission or proof of installation.

Selection is explicit:

- `default` or `latest`: resolve the repository's actual default branch once.
- `branch`: resolve an exact branch (including slash-delimited names).
- `tag`: resolve an exact lightweight/annotated tag to its commit; bounded peel.
- `commit`: verify a complete commit SHA belongs to the selected repository.

Malformed selectors, conflicting identity or a denied/unavailable source
produce no successful selection. Repository identity is checked before and
after the lookup, and the returned commit is fixed for the request. The
existing deployment broker and its admission policy are not altered by this
read-only component.

Block 2 is separate: follow Remote Rust's product-owned provider registration
contract so trusted installed packages can register metadata locally through
a standard provider interface. Registration records installed state rather than
granting remote execution authority; the local installer identity, package
provenance, transport permission and independent receipt remain distinct.

## Deployment authorization (integration #534)

An enabled, independently attested node and an installed provider declaration
are both required. The provider's trusted manifest supplies the application,
checkout, runner and pinned 40-character revision; the MCP caller supplies
**none** of those filesystem paths or commands.

- `node_deploy_discovery` (`gway:read`): reads the live provider declarations
  on the attested node, returning only canonical source IDs, fixed aliases,
  pinned target revisions and declaration status. `declared` does not prove
  runner availability or an installed application revision. Enrollment
  capability inventory is separate and is not live deployment discovery.
- `node_deploy_preview` (`gway:read`): verifies current Watchtower eligibility,
  pinned SSH node identity and a correlated node declaration. The caller's
  optional `revision` is `main` only. The response returns the installed
  declaration's pinned revision, not proof of a deployed application release.
- `node_deploy` (`gway:execute`): validates the OAuth execution principal,
  node eligibility, application and 32-character request ID; persists an
  idempotent, principal- and host-key-bound ledger claim before dispatch. The
  node-local executor checks the currently installed declaration/revision
  again, creates a durable receipt, then launches only the declared runner as
  the configured non-root identity. A missing acknowledgment is **uncertain**,
  never an invitation to dispatch the same ID again.
- `node_deploy_status` (`gway:execute`): reads the existing request's
  correlated node receipt. A caller may not use another principal's ID, change
  the application/revision, or treat an unverified response as success.

The code-owned aliases `gway-lcd-sound` and `gway-agent-ops` normalize to
`lcd_sound` and `agentops` before preview, request binding and status checks.
The provider installation revision and declared deployment target are distinct.
`main` selects the already installed target pin; it does not fetch or refresh it.
A provider-owned provisioning workflow must refresh and publish a verified pin
before a new request. Existing requests stay bound to their original pin.

The request carries `node`, `application`, optional `revision="main"`,
and a server-reconciled `request_id` for start/status. It carries no shell
arguments, sudo target, systemd unit, checkout path or arbitrary SHA. The old
privileged `gway-remote-deploy.service` path and its dedicated sudo grant are
**retired** in the integration. A provider without a valid installed
declaration is ineligible even if its repository exists.

The node broker uses a private operator-owned receipt directory, exact
declaration validation, atomic receipt writes and a bounded worker. Receipt
states and Git checkout HEAD must not be presented as proof that a particular
application release is installed. The integration does not implement a general
rollback of application releases; its Ansible executor identity cutover has a
separate verified atomic SSH/sudoers/identity compensation path.

## Managed deployment cleanup (#1043)

The existing typed deployment broker launches its exact pinned worker in a
transient unit under the configured non-root systemd user manager. The runner's
existing 1800-second deadline is unchanged; the unit has the existing stop
grace and runtime margin. Generic node_exec retains its ordinary 60-second
budget. Do not use generic node_exec or the retired local unmanaged broker
run command to install providers.

Before invoking the declaration, the worker durably binds the request,
declaration digest, kernel boot, cgroup and mount namespace under the provider
lock. Runner exit or timeout is only a staged outcome. The next status poll
or deployment admission reconciles that exact binding using the same independent
kernel cleanup check as node_exec. Only verified empty/removed cgroup (or a
verified changed boot) allows terminal publication and removal of the durable
provider fence. Missing or ambiguous evidence retains the fence. A timed-out
runner remains running with cleanup_pending and runner_timeout until that
proof exists; the terminal outcome is failed with no invented exit code.
A crash without a staged outcome remains uncertain even after verified cleanup.
A different request cannot invoke a runner while cleanup is pending; the same
ID never replays. An unresolved legacy running aggregate without a kernel
binding requires operator review and is not automatically retired.

This proves cleanup only for the bound unit under the trusted recipe contract,
not arbitrary privileged work deliberately moved outside its cgroup. The
existing user manager cannot necessarily signal sudo/Ansible descendants
(confirmed by gway-001 incident requests a2162026121402120000000000000044
and a2202026121400040000000000000012). A surviving privileged process
therefore blocks further broker deployments rather than releasing the fence.
No new sudo grant, privileged helper, daemon, or claim of guaranteed privileged
termination is introduced. Provider recipes remain responsible for service
activation and application rollback; runtime health never substitutes for
cleanup proof or retroactively changes a timeout to success.

Rollout requires independently draining legacy deployment workers and checking
the existing selected user's systemd manager and cgroup-v2 identity on each
eligible node (including the ABB deployment-only receiver). If unavailable,
stop rather than fall back to detached or privileged execution. This PR's
disposable fixtures do not certify a live privileged termination or ABB
manager availability; those operational gates remain separately authorized.

### Package replacement admission

Ordinary compatible updates do not freeze admission. Each process resolves
its package directory at import, and both generic executor workers and typed
deployment workers start from that exact immutable release. Installed release
directories are retained, so a queued launch, running worker or rollback does
not depend on the mutable package pointer.

A matching positive `LIVE_PACKAGE_COMPATIBILITY` declaration in the two
immutable releases is the reviewed contract for concurrent ledger readers and
writers. Do not retain this value across an incompatible SQLite, receipt or
authorization-contract change. Compatible replacement uses the existing
installer lock, atomic pointer switch, import verification and rollback.
Watchtower keeps its release/rollback journal and checks primary gate ownership
without opening or freezing the auxiliary coordination ledgers. Existing explicit fences and unfinished journals must
not be overwritten or cleared by an ordinary update.

The typed broker still serializes its claim with the existing node admission
gate when exceptional maintenance is in progress. It retains the provider
lock, per-request lock, exact declaration and revision checks, durable staged
outcome and independent cgroup cleanup evidence. A pending deployment cleanup
prevents a conflicting deployment, not compatible package replacement.
Historical receipts remain unchanged, and duplicate requests never replay.

The first installation of a release declaring live compatibility, and
unmarked or incompatible legacy transitions, require explicit owner maintenance authorization (`--maintenance-transition`
on the existing installer/stager, or `gway_remote_maintenance_transition=true` /
`mcp_maintenance_transition=true` on the respective Ansible play). Ordinary
updates refuse these transitions before acquiring a gate or switching the
pointer. After that one-time adoption, matching epochs take the compatible path.
The reviewed forward memory-admission adoption (epoch 1/capability 3 to
epoch 2/capability 4, gateway profile ledger 2 to 3) is also handled by the
ordinary exact-revision installer. It is not a live-compatible update:
the node uses its existing local admission fence and bounded drain, and
Watchtower uses only its primary execution ledger fence. AgentOps coordination
and canary coordination ledgers are not opened or frozen. Existing ownership,
drain, verification, rollback and receipt checks remain in force; reverse
and unrecognized transitions still require explicit maintenance. The ordinary gway-001 backend pair refuses to automatically
transition a pre-v3 broker: use the existing operator-owned maintenance
boundary after independently quiescing legacy ingress and direct deployment
routes. No cross-host freeze/thaw choreography is performed by the ordinary
backend pair. A failed transition must be reconciled against the existing
journal and its exact ownership; do not retry deployment or force thaw.
The ABB receiver remains separately operated. No new service, privilege,
maintenance database or timeout is introduced.

## Provider ownership and applicability (#724)

The gway-001 audit identifies three currently authorized broker applications:
`repo` (existing), `lcd_sound` and `agentops`. The latter two register
their runner via root-controlled provider publication from clean detached
full-SHA checkouts owned by the existing installation user. No client-supplied
paths or fresh credentials are involved. Their provider repositories document
the staging and pin-refresh procedure. Existing declaration targets are retained
on ordinary provider republication; an explicit approved pin refresh is
required to change the desired target. Do not prune a referenced checkout.

`android` is part of GWay Remote's deployment, not a separate independently
authorized broker application. `ocpp` and `odoo` have separate service
deployment ownership and live operational constraints; `webos` has its
own device deployment flow. All four remain without broker declarations until
a separately reviewed revision-pinned runner and node authorization exist.
Runtime sidecars (for example AgentOps runtime metadata) are not applications.
Inventory and provider presence alone never confer deployment eligibility.

Sanitized failures include invalid/unknown application, disabled provider,
missing/invalid declaration, declaration drift, permission denied, missing
request and transport/protocol unavailability. A correlated run error is
reported without releasing or retrying an uncertain dispatch claim. Preview
and discovery do not change node state.

## Read-only workspace inspection (integration #538)

`workspace_inspect` maps to `workspace.inspect` with the existing
`gway:read` OAuth scope and authenticated bridge envelope. Like federated
`provider_read_call` and `file.read`, it uses the **same already configured
Watchtower→node pinned SSH transport** (`execution.relay.transport`).
It does not need a new SSH account, private key, bearer credential, approval,
transport selector, or independent read session. The application operation
determines whether a call is read-only; no SSH identity is switched by scope.

The gateway verifies the existing OAuth bearer and node authorization before
dispatch; the node protocol accepts only `node`, `repository` and a
server-generated correlated request ID for this operation. It never accepts
caller-provided checkout paths or arbitrary commands. The protocol's trusted hostname is the node identity. Checkout roots are
derived **only** from pre-existing, installed node-owned records:
root-provisioned MCP provider manifests with a deployment checkout, or the
existing AgentOps repository policy plus its registered workspace root. A
local Git origin must match the requested repository and the checkout must
be accessible, non-symlinked and non-world-writable. No new
`GWAY_WORKSPACE_NODE` or `GWAY_WORKSPACE_INSPECT_CONFIG` variable, allowlist
file, SSH identity, OAuth token, or additional approval is needed. No
filesystem-wide discovery or arbitrary caller-provided paths are permitted.

Unregistered, ambiguous, private/inaccessible or otherwise unsafe workspaces
return explicit `unknown` Git evidence; CI/deployment information also
remains `unknown` until independently verified, never inferred from local
checkout HEAD. The node executor is **not** elevated to the operator account
to inspect private AgentOps workspaces. Missing authenticated transport,
wrong node, malformed registration or SSH failure remains fail-closed.

The gateway must never impersonate a node by using a Watchtower-local
workspace environment fallback. Existing `node_file_download`/`file.read`
reader isolation, limits and correlation are unchanged.

## Rollout and acceptance boundary

No node installation, new credential, privilege migration, Watchtower service
restart, release activation, or application deployment is performed by merging
this code. An already configured and attested node SSH relay can be used by
`workspace_inspect`; live Git observations require an already registered and
readable checkout. In the gway-001 read-only field audit, existing provider
manifests did not contain deployment checkouts and the operator-private
AgentOps workspace was inaccessible to the isolated executor; therefore
this PR does not assert a live positive Git observation. Offline CI cannot
prove those runtime prerequisites. Do not enable access to new nodes implicitly.

For `arthexis/odoo-gelectriic`, deployment remains repository-owned and
independent of this broker. A future trusted, root-owned installed-release
receipt must bind repository, installed 40-character revision, release path,
manifest digest, timestamp and successful active-link verification. Until
that separate adapter exists, report `installed_sha=unknown`; neither Git
HEAD nor a `current` symlink establishes the installed release.

## Reading progress on the existing deployment (#1232)

Keep the original node, application and request_id. Call node_deploy_status
after admission or an uncertain acknowledgement. Never replay a start to
discover progress. A duplicate start is still subject to declaration drift
checks. Only an owned, correlated status may report an absent node receipt.
An inaccessible Watchtower ID is still denied.

The additive progress object accompanies the legacy status/result. It reports
repository (resolved request owner/name or historical mapping), repository_source,
observed_repository, repository_match, authorized_revision, selected_revision,
installed_revision, installed_revision_precision, revision_match, launcher_uid,
health, phase, outcome, reason, next_action, retry_eligible, mutated, timestamps
and elapsed_ms. Times are UTC observations on one host. Elapsed time covers
receipt creation through terminal publication, including cleanup and any delay
until reconciliation. Polls recompute active age in memory. No percentage or
installer-internal step is inferred.

| Observation | Interpretation |
| --- | --- |
| queued / waiting_for_reservation | Accepted or awaiting owner admission. Continue polling. |
| preflight / staging | Worker checks or preparation of the managed execution fence. |
| activating / verifying | Fixed runner invocation or independent probe and cleanup. |
| deferred | Capacity or reservation prevented execution. Wait for clearance and obtain admission for a fresh request. |
| rejected | Review permission, policy or prerequisites before requesting admission. |
| absent / unknown | Reconcile the same request. Lost connectivity, stale evidence and interrupted workers never authorize replay. |
| failed | Inspect failure or verification mismatch before further action. |
| verified | Successful runner, confirmed cleanup, matching full active SHA and positive probe within this deployment. |

The durable state succeeded still denotes runner exit zero. Use progress.outcome
for verification. A short release prefix, missing probe, moving pointer or
legacy receipt cannot verify an exact SHA. The selected revision is the resolved
full SHA; a blocked workflow may still identify it without acquiring authorization
(the legacy authorized_revision remains null). Observed revision precision is
full, prefix, development or unknown; revision_match is exact, prefix_only,
mismatch or unknown, and never substitutes for the independent health/cleanup
verification. Terminal verification uses the immutable selected SHA, not a
later resolution of main. Legacy and selected fields, when both present, and
any explicit receipt revision must agree. Without the legacy field, a matching
correlated receipt revision is required; a selected SHA by itself proves
nothing. The report can represent a canonical repository identity independent of
application aliases. Existing typed receipts retain their historical mapping; the
existing appliance workflow passes its resolved owner/name directly. A malformed
explicit identity or contradictory repository evidence cannot be verified; an
unmapped repository requires matching independent repository observation to
verify. Absence of an observed repository is not inferred as a match.
This changes evidence interpretation only, not execution admission.
The launcher_uid is the effective local numeric UID at the
installer invocation boundary, not a claim about subprocess privilege changes.
Prior receipts without this observation retain null; no account is inferred
from the current node or transport. These additive fields neither change
admission nor authorize another repository or revision (#1396). Health is a snapshot at observed_at,
not a live guarantee. For on-demand tools the probe checks executable readiness.
A changed active pointer proves a mutation. Equal pointers cannot rule out
other writes, so mutated remains null in that case. False means the installer
did not start. Retry eligibility never overrides authorization or permits a
second dispatch of the same ID.

The node samples registered local evidence under existing locks. It skips
the probe near the worker deadline. Progress uses the existing pending receipt
only at phase changes. The first cleanup proof may finalize a receipt and the
first terminal observation may advance the ledger. Further polls do neither.
No new log, CI lookup, branch lookup or installation path is involved.

The separate existing CLI deploy dispatch follows the exact Actions run ID.
It cannot prove application installation. Appliance Deploy calls deploy-batch
for manual targets. Each results row adds progress with workflow_run_id, node
and repository, using synchronous installer return and the shared local probe.
A staged Bastion remains staged. A workflow ID is never used as an MCP ID.
The asynchronous manual_deploy_async library is not the node_deploy route.

### Disposable comparison

31 iterations per case, fresh SQLite ledger, mocked pinned transport with
5 ms per exchange, no real nodes or installers. The baseline at 1d5b92a
uses preview, submit, terminal status and one modeled follow-up inspection
for combined revision/health or blocking cause. The new status includes that
evidence. Median end-to-end gateway times in ms were 32.54 to 28.78 for
normal and 35.19 to 24.44 for capacity deferral (4 to 3 exchanges each).
The preview is internal, so caller requests go from 3 to 2. A client already
reading only raw runner state saves no exchanges. These numbers exclude
actual installer, local probe and network costs.
