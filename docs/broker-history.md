# Broker receipt administration

Local executor account only, from the installed CLI outside a Remote job.
A running job occupies the ledger and must never administer its own history.
No wildcard, batch, age threshold, force option or remote operation exists.

    gway-remote broker-history preview REQUEST_ID
    gway-remote broker-history archive REQUEST_ID --confirm-sha256 PREVIEW_DIGEST

Each preview covers exactly one lowercase 32-hex ID. Review application,
outcome and original digest before consenting with consent_sha256. It binds
the current status bytes, account, machine, boot and broker directory to
the original receipt. Preview reads only that ID and the corresponding
status. Exit 3 means ineligible or unavailable. Never manufacture a pin.
Consent is checked again under worker, request, publication, local operator
(where applicable) and executor admission exclusion. The SQLite transaction
never changes job data. A conflicting gate, cleanup or pending publication
blocks commit.

Only a superseded successful terminal with explicit verified cleanup, matching
healthy installed revision and no unknown fields qualifies. Current status
must independently meet those criteria. The archive retains exact original
bytes and the operator UID, consent digest, time and node. The sole commit is
atomic replacement by a compact terminal claim retaining the ID. Replays
cannot start another worker. Queries verify and return the original record.
If interrupted before replacement the original is still authoritative.
Preview again and inspect the preserved archive before retry. A conflicting
archive or invalid digest requires operator investigation.

This is retention, not a storage reclamation guarantee. The active claim
remains visible to existing maintenance checks, with the same state and
cleanup verdict. No cleanup, lease release, admission or cancellation occurs.
An accepted request can still be claimed by a delayed worker. Archival as
unknown would require an independently enforced irrevocable revocation of
that exact claim and evidence of settled effects. The broker does not yet
supply that contract. Neither an elapsed deadline nor an operator statement
supplies it. Unverified terminals are also ineligible.
