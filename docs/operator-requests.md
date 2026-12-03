# Operator Requests (epic #851)

## P0a — isolated ledger

The request ledger is deliberately separate from the existing globally readable
Activity Feed. The ledger is now connected to an opt-in loopback HTTP API; production permissions, routing and activation remain unchanged. No MCP tool or answer execution is enabled.

A request has an immutable 32-hex ID, task ID, title, question, up to eight
choices (stable IDs and labels), multiple-selection and text permissions, and
an absolute RFC3339 expiration within seven days. Producer and designated
responder are distinct authenticated root principals, supplied by the trusted
adapter, not the body. Answers have a 32-hex receipt ID, selected IDs and
optional text. Selection order is canonicalized; immutable replay returns the
original receipt, not a new decision. Existing IDs cannot be replaced. A
response or cancellation wins a serialized SQLite write transaction. Expiry is evaluated at read and mutation time against a durable, nondecreasing server-clock floor; expired rows remain tombstones. The producer may cancel only a pending request.

The ledger requires a private owner directory, a dedicated 0600 database,
WAL and FULL synchronous commits. It bounds request count (4096), DB pages
(64 MiB), WAL admission (8 MiB), response payloads and page sizes. There is no
automatic deletion or resurrection. Capacity exhaustion fails closed. Before production use, define explicit backup/retention/tombstone handling and verify time synchronization. A clock that moves backwards cannot resurrect an observed expiration; time must catch up before additional wall-clock expiry can advance. Do not point
the ledger at the activity feed database.

## Integration contract for subsequent phases

- Watchtower: authenticate each call, resolve a stable root principal,
  reload exact producer/responder grants, and derive the responder from
  authorized configuration. New dedicated respond permission must not imply
  general execution or publication; publisher must not acquire response
  authority. Return generic errors without question text or internal IDs.
  Publish only a redacted reference into the existing feed (no question or
  answer bodies); private API returns the request to the designated operator.
  Review route ownership, duplicate keys, HTTP/body limits, HTTPS,
  rate limits, backup and retention, disabled-by-default behavior.
- CLI and MCP: create/get/cancel, list pending, answer; stable IDs on retries;
  never interpret user text as commands. Request publication/notification
  projection must be recoverable on failure. Support a bounded wait and
  durable continuation rather than indefinite model polling.
- Android: action card retrieves current private request, renders single/multi
  choice or free text, submits a stable receipt ID, reconciles conflicts and
  expiry. Read/dismiss is independent of answer/cancel. Native notification
  keeps sensitive contents private; text entry via authenticated app.
- AgentOps: persist task/thread binding; release slot while waiting; resume
  exactly once via durable compare-and-set receipt consumption; reconcile
  process crash and cancellation; no command interpolation.
- Codex: use the supported app-server structured request/question interfaces
  after version/contract verification. Execution approval remains a distinct
  privileged mechanism and must not be granted by a general operator answer.

## Testing

Run `python3 -m unittest tests.core.test_operator_requests -v` on an isolated
checkout. Test fixtures are synthetic; no production database is opened.

## P0b — private loopback HTTP API (default off)

The Watchtower gateway recognizes these routes but returns 404 unless the
operator explicitly enables the service with `GWAY_OPERATOR_REQUESTS_ENABLED=1`
and a dedicated absolute `GWAY_OPERATOR_REQUESTS_DATABASE` path in a private
service-owned directory. There is no nginx route, automatic configuration,
credential issuance, or production activation in this PR. Missing/unsafe
configuration leaves the existing gateway available and the request service off.

| Method | Path | Exclusive scope |
|---|---|---|
| POST | /api/operator-requests | gway:request-publish |
| GET | /api/operator-requests?after=0&limit=20 | gway:feed-respond |
| GET | /api/operator-requests/{id} | either, only assigned role |
| POST | /api/operator-requests/{id}/answer | gway:feed-respond |
| POST | /api/operator-requests/{id}/cancel | gway:request-publish |

The new scopes are issued via the existing trusted console path only, not
via generic OAuth, and never imply read, execute, or ordinary feed publishing.
The fixed root-owned `/etc/gway-remote/operator-requests.json` uses schema 1
and an exact grants mapping. Each producer has one designated responder;
responder grants do not confer producer authority. Example (IDs synthetic):

```json
{"schema":1,"grants":{"aaaaaaaaaaaaaaaaaaaaaaaa":{"enabled":true,"role":"producer","responder":"bbbbbbbbbbbbbbbbbbbbbbbb"},"bbbbbbbbbbbbbbbbbbbbbbbb":{"enabled":true,"role":"responder"}}}
```

Existing requests retain their original principal binding. Disable/revoke the
corresponding credential to stop access; reassignment does not migrate pending
requests. No answer, question or request reference is yet projected into the
global activity feed. The private pending list is the durable discovery source;
Android notification projection and reconciliation are subsequent work. The
request ledger is not a generic command approval API.

Validate the real gateway using `python3 -m unittest tests.core.test_operator_requests tests.core.test_operator_requests_http -v`.


## P1 — client CLI and local MCP adapter

Provision a private, owner-only (0600) `~/.config/gway-remote/operator-requests.json`
and a separate 0600 token file for the intended role. This is not the existing
Activity Feed token. Example configuration (synthetic endpoint and path):

```json
{"endpoint":"https://remote.arthexis.com/api/operator-requests","token_file":"/home/operator/.config/gway-remote/request.token","role":"producer"}
```

Use the console-issued request publisher scope for producer clients; the
responder credential must remain exclusively with the authorized operator.
The client requires HTTPS, rejects redirects and proxies, and never accepts
credentials through CLI or MCP arguments. These examples require the reviewed
Watchtower HTTPS route and grants to be provisioned first; this PR does not
activate them.

```sh
gway-remote notify "Deployment decision" --request \
  --message "Which target?" --task-id codex-thread-123 \
  --choice "canary:Deploy to canary" --choice "hold:Hold deployment" \
  --allow-text --expires 1h

gway-remote request get REQUEST_ID
gway-remote request wait REQUEST_ID --seconds 300
gway-remote request cancel REQUEST_ID
```

`request create` accepts the same interactive options (without `--request`).
Single selection is the default; `--multiple` enables multiple choices.
Use `--allow-text` without choices for a text-only question. Existing
noninteractive `notify` commands still enqueue ordinary feed events.

The create command emits the generated request ID and absolute expiration
to stderr **before submission**, then emits the authenticated server record
as JSON on stdout. For durable automation, generate and persist a stable
32-hex ID and absolute RFC3339 expiry before calling create; use `--id`
and `--expires-at` on every retry with the identical question. A lost HTTP
reply must be reconciled via get or identical replay, never by creating
a fresh request ID. The request client does not automatically retry writes.

Use `--wait [SECONDS]` with create/notify or `request wait` for bounded
local polling (1–3600 seconds, default 300, nominal five-second interval;
each HTTP call has its own four-second socket timeout). Waiting returns
exit 0 for answered, 2 for still pending, 3 for expired/cancelled, and 1
for failures. Ordinary create/get operations return 0 when a receipt is
retrieved, irrespective of its state. Local wait is not an AgentOps
suspension or automatic continuation.

With a separate responder configuration, the operator can use
`gway-remote request pending` and
`gway-remote request answer REQUEST_ID --id ANSWER_ID --select canary`.
Use `--select` repeatedly for multiple choices or `--text` for text.
Answer IDs are caller-generated stable 32-hex IDs.

### Codex MCP

Register the local stdio adapter in the producer's Codex MCP configuration:

```toml
[mcp_servers.gway_operator_requests]
command = "gway-remote"
args = ["request-mcp"]
```

An optional `--config` argument selects a separately provisioned private
configuration. The producer tool catalog contains `request_create`,
`request_get`, and `request_cancel`. The responder catalog contains
`request_pending`, `request_get`, and `request_answer`. Both catalogs
use the same HTTPS client and server-side role enforcement; neither is
exposed through the general Watchtower execute OAuth gateway. Creation
requires a stable ID and absolute expiration supplied by the caller.
There is intentionally no long-running MCP wait tool: use durable task
continuations in P3 rather than consuming repeated model calls. The
native Codex question adapter (P4) and Android notification delivery
(P2) are not implemented by P1.


## P2 — Android operator requests

The production Android app has a dedicated "Solicitudes de operador" module,
a shortcut on Home when configured, and a separate password-masked responder
token setting. This token is stored encrypted using Android Keystore and
is sent only to the fixed first-party HTTPS origin `remote.arthexis.com`
and `/api/operator-requests`. It is not the mobile API or feed token; it
cannot be sent to a custom mobile API endpoint. No request connection or
responder-token setting is enabled in the isolated canary package.

The panel reads authenticated pending pages, supports radio and multiple
selection plus an optional text answer, and requires explicit confirmation.
Answer receipt IDs are stable for the same request and canonical answer;
ambiguous POST failures are reconciled with a fresh authenticated GET.
The panel reports pending, expired, cancelled and already answered states
without claiming success before the server confirms the receipt. Drafts
are held in memory, not persisted, and no question/answer is put into the
global Activity Feed. If the app restarts, pending questions are rediscovered
from the server. There is no offline send queue.

A separate opt-in WorkManager worker checks the private pending list on
app launch/resume and approximately every 15 minutes (OS scheduling applies).
It shows a generic private native notification with a "Responder" action
that opens the request module, without exposing the question body, choices,
answer, task identifier or credential in notification content. A stable
summary notification is refreshed while questions remain pending and cleared
on an empty list or denied/unavailable route. Dismissal does not answer
or cancel a request; the summary may return on a later check. Direct lock
screen replies and push delivery are intentionally not implemented.
Notification permission remains subject to Android settings.

The public HTTPS route, production grants, deployment and owner-reviewed APK
publication still need separate activation. Unit and Compose tests exercise
synthetic requests; no actual operator answer or production task is executed.

## P5 — local LCD integration

The request CLI accepts a private role-specific config before its subcommand:
`gway-remote request --config /absolute/private/responder.json pending`.
This does not alter the default producer config or provision any authority.
The optional local LCD client in arthexis/gway-lcd-sound#95 can display a
private generic pending alert and confirm a supported single-choice answer
through the existing physical-button modal. It needs an explicitly
provisioned responder credential belonging to the designated root principal,
never a producer token. Only a trusted operator console may be configured;
do not provision responder authority on an unattended agent host. Android
remains the full text/multiple-choice client. No LCD hardware or credentials
are enabled by this PR.


## Controlled Watchtower activation

After protected CI and deployment of the exact activation revision, run on
the existing Watchtower operator console from a clean reviewed checkout:

```sh
sudo ansible-playbook -i localhost, -c local \
  ansible/playbooks/watchtower-operator-requests.yml \
  -e operator_requests_authorize=true \
  -e operator_requests_revision=FULL_INSTALLED_REVISION
```

The dedicated request DB lives in a private subdirectory of the already
capacity-bounded 512 MiB Feed volume, separate from the feed and auth DBs.
The gateway verifies mount ownership, capacity and directory identity
before activation. The request budget (64 MiB DB, 8 MiB WAL admission)
and feed budget (256 MiB DB, 32 MiB WAL admission) fit the shared
filesystem; the volume remains the final hard bound. No formatting,
resizing, new listener or credential issuance. The playbook initializes
an empty root-owned grants file only if absent, verifies existing MCP and
Feed endpoints, and installs only the exact HTTPS locations with no
caching or access logging. Anonymous requests must return 401. A failure
restores prior proxy bytes and the activation setting; private data and
existing grants are preserved.

### Initial canary retention and recovery

Keep the 4096-request hard cap and all immutable IDs and terminal receipts.
No automatic deletion, reset, or replay from an old backup. Review capacity
before enrolling further producers. Keep question text free of secrets and
customer data. For a consistent backup, the Watchtower operator must use
SQLite's online backup API as the gateway owner to a separately provisioned
private backup destination with restricted access and bounded capacity;
verify integrity and preserve the request clock floor. Never copy only the
live database file while WAL is active. Do not automatically restore a stale
snapshot: it may resurrect answered IDs or lose replay evidence. If recovery
is required, first disable the route, revoke affected credentials and
reconcile all originating tasks; explicitly review any restored ledger
before reactivation. Automatic archival and rotation are not implemented.

### Credential enrollment and acceptance

The empty grant policy permits no producer or responder. Enrollment remains
an owner-console operation: issue dedicated producer and responder scopes
using the existing trusted bearer issuer, store credentials only in
owner-private files or the Android encrypted token setting, and configure
the root-owned policy with the exact principal IDs. Never print tokens to
automation output, chat or issue comments. Grant only the intended producer
and operator. A separately scoped responder credential must not be installed
in the same OS UID as an unattended agent producer. In particular, do not
enable physical answering on a shared agent host merely because it has an
LCD; use Android unless a separately trusted operator console is available.
Do not enable AgentOps flags before authenticated end-to-end canary testing.


### Interactive enrollment on Watchtower

From your own trusted interactive Watchtower SSH terminal (not a logged
automation, agent or ChatGPT tool), run the installed root-owned runtime:

```sh
sudo python3 -I /opt/gway-mcp/current/run.py bearer issue --scope gway:request-publish --days 30
sudo python3 -I /opt/gway-mcp/current/run.py bearer issue --scope gway:feed-respond --days 30
```

Type the exact displayed scope to authorize each issuance. Each token is
shown once, only on the interactive console. Never paste it into chat,
shell arguments, issue comments, or the other role's configuration.
The public principal ID is the 24 hex characters after the `gwr_` prefix
and before the next underscore. Bind the two public IDs on Watchtower:

```sh
sudo python3 -I /opt/gway-mcp/current/run.py bearer bind-requests PRODUCER_ID RESPONDER_ID
```

Type `bind-requests` when prompted. The binding verifies live, unrevoked
root credentials with the two exact dedicated scopes. It atomically
adds the intended grant pair, preserves all existing grants and refuses
to change an existing producer binding or re-enable a disabled grant.
Identical binding is idempotent; no gateway restart is required. If a
binding is wrong, stop and review the grant snapshot and revoke the
unneeded credentials explicitly. Never retry issuance merely because a
token was lost.

Install the producer token privately in the intended producer account's
0600 token file and configure the separate request CLI JSON as described
above. Use a trusted terminal and an editor (or securely hidden input);
do not use a token on a command line. On Android 0.2.811, open
Configuración, find Solicitudes de operador, enter only the responder
token and save. Do not install that responder token on gway-001 while
the same UID runs AgentOps. For initial acceptance, submit an innocuous
test question from the producer CLI and answer it on Android. Verify
the exact receipt with `gway-remote request get REQUEST_ID` before
enabling the optional AgentOps flags. The request panel can refresh
immediately; background notifications are scheduled, not push.


## Existing identities (preferred)

Operator questions communicate uncertainty and guidance; they are not hard
execution approvals. Keep sandbox/approval policies separate. No additional
token issuance is required for the enrolled gway-001 + production Android
path. The old dedicated scopes remain optional for other producers.

Watchtower binds the existing enabled gway-001 Feed root principal to the
logical mobile operator inbox. Retrieve only its public ID from the node
owner's private Feed config, not its token:

```sh
python3 -c 'import json,pathlib; print(json.load(open(pathlib.Path.home()/".config/gway-remote/feed.json"))["principal"])'
```

In an interactive trusted Watchtower console:

```sh
sudo python3 -I /opt/gway-mcp/current/run.py bearer bind-requests PRODUCER_ID mobile
```

Type the requested confirmation. Add `--allow-local-reply` on initial
binding if the operator also wants physical LCD replies. This permission
intentionally allows the same node identity to list and answer **its own**
questions; it is not proof of human presence. It cannot access questions
from another producer. Existing bindings are not silently changed. This
is a routing/communication policy, not an execution approval.

All existing authenticated mobile devices share the mobile inbox, like
the existing mobile Feed trust domain; a read-authorized mobile key can
reply to questions but cannot gain execution permissions by doing so.
The gateway verifies the mobile credential through the existing pinned
WireGuard health endpoint, never interprets MCP bearer credentials as
mobile credentials, and requires the explicit mobile inbox binding.
The Android module automatically uses the existing normal connection
only when its origin is the canonical Watchtower HTTPS origin. There is
no additional token entry. Other origins are not sent to Watchtower.

Without a separate request configuration, CLI/AgentOps uses the existing
owner-private Feed configuration and token file in place. For a local LCD
reply use the companion client or `gway-remote request --local-reply
pending`; the local reply option does not create questions. Dedicated
explicit configs still work. Do not issue new credentials for this flow.
No automatic enrollment, grant changes, or enabling AgentOps execution
flags is performed by these source changes.
