# Federation discovery health (#817)

The existing five-minute Watchtower execution-health service also probes the same
pinned inventory using read-only provider_list. It writes separate, bounded
periodic_federation_receipts to the existing private ledger. No ordinary
execution request or additional timer is created.

A discovery transport failure receives at most one retry; permission rejection
and malformed catalog data are not retried. Journal entries include node,
provider_list stage, attempt, bounded failure category and elapsed milliseconds
without credentials, arguments or stderr. A successful retry records recovery.

mcp_source_status includes per-node discovery status and a partial flag.
A route previously validated in the last five minutes may be classified as
temporarily unavailable (HTTP 503) only for its previously authorized operation
scope. This historical metadata cannot authorize or dispatch a call. Unknown
routes and authorization failures stay denied. No provider invocation is
automatically retried; after an interrupted write, reconcile before resubmitting.

Monitor receipts distinguish available, unavailable, denied, invalid and
degraded catalog counts and mark recovery. A deliberately removed provider may
reduce the observed count and remain degraded until its baseline is reconciled;
do not silently treat a missing provider as healthy. The monitor does not change
registration or permissions. Inspect the private journal and receipt ledger via
the existing operator access. Retention follows the existing seven-day window.
