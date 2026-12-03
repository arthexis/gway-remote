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
