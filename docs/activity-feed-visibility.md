# Recent activity and receipt retention (#1159)

The two list directions, including mobile, MCP and JSON Feed, filter before
LIMIT. An optional visible_until UTC timestamp on list receipts means
exclusive end of visibility. Keep direct sequence lookup, original payloads
and replay keys through normal retention. The Android client uses that
timestamp for display only. Missing deadlines are open ended.

* Count 24 hours from server receipt for agentops.accepted and
  agentops.finished (info or success), fleet.contact_restored, fleet.recovered,
  fleet.identity_verified and deployment.skipped. Never infer state from a title.
* Verified deployment, rollback and fleet.registration_removal_verified
  success receipts get seven days. A registration removal remains open
  unless explicitly verified by the same producer for the same operation
  and node. Current inventory emits no such verification. Enrollment alone
  is insufficient. Do not grant new event types just to expire old entries.
* Later contact restoration resolves a contact warning for that node.
  Verified rollback resolves related deployment failures. Both occurrence
  and receipt ordering must agree. Count from resolution receipt.
  No arbitrary success or shared issue number clears failures.
* Scope summary and resolution by producer, source, category, node,
  repository and correlation ID. Only a stable operation ID allows
  accepted/finished or deployment step folding. AgentOps legacy receipts
  without correlation IDs age separately. Unknown types have no short TTL.
* Server UTC, canonical microseconds and an in-process read high-water mark
  handle delayed events and backwards clock steps between page requests.
  After restart the host clock must be correct. No persistent clock writes.
* The existing maintenance batch deletes eligible feed copies only after
  configured retention (normally 180 days), preserving replay protection
  until then. Unresolved warnings, errors and removals remain protected.
  Capacity can be reached if those accumulate. Monitor existing status.
  No source ledger changes. After normal purge an old ID can be new again.

First open builds a SQLite expression index for existing receipts within
the existing page budget. Check free database and WAL headroom before
rollout. There is no new service or schedule. See gway-android #18 for
offline rendering. Notification delivery rules are separate.
