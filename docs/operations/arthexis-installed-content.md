# Installed Arthexis content and read-only evidence

Design for review. The companion test is an in-memory model with two synthetic
regular files. It cannot certify a node or authorize a repair. This change
adds no command, dispatch, deployment hook, credential or production writer.

## Release decision

Keep both Remote #1380 and Arthexis #947 in draft until recovery is available.
The proposed admission script checks the merged PR and its seven-day job
window before considering legacy push runs. Even if all four push checks
are green, an expired revision cannot reach provider reconciliation.
Merging Remote alone would immediately affect the next manual request.
Preserve the current route until an independent recovery path has been
reviewed and verified. Never turn a blocked request into an automatic retry.

## Existing evidence and missing link

- The ABB install playbook creates the virtual environment inside the source
  checkout. Its completion marker records the Git revision. Neither HEAD
  nor this marker measures installed bytes.
- The broker hashes the deployment declaration (schema, checkout, runner,
  revision). The history archive hashes a serialized receipt. Neither digest
  authenticates the activated filesystem. Keep these contracts unchanged.
- The current broker can finalize pending cleanup while checking status.
  Do not call request_status, deployments_drained, accept, or the existing
  lock helper that creates files in a read-only observer.

## Future activation record

Only the trusted activation path for a **new** installation can produce a
candidate. Collect it after final writes, under exclusive mutation controls.
Measure the entire immutable runtime, including the bridge, .venv and the
interpreter actually resolved. Enumerate entries in deterministic byte order.
Bind paths, type, owner, group, permissions, relevant security metadata, size,
file SHA-256 and link topology in a versioned canonical manifest. Account
explicitly for interpreter links and system runtime dependencies. Reject
unresolved external targets, writable code, unexpected hard links, mounts,
special files and changes during traversal. Use descriptor-relative,
no-follow reads with before/after identity checks. Move mutable caches outside
the measured tree or disable them before activation. Do not silently exclude
bytecode or directories. Keep secrets and mutable application data separate.

Bind the candidate to the node, application, deployment request ID, release
and Remote recipe revisions and content digest. After the broker confirms
successful installation, matching installed revision, health, zero exit and
verified cleanup, bind the final receipt digest too. Define that digest over
the original terminal bytes, including when the original is later archived.
A separately protected, root-owned append-only record must survive operator
receipt changes. Use a new schema outside existing declarations and receipts.
A candidate is never sufficient. Exclusive creation, fsync and atomic
publication must leave an interrupted or conflicting record ineligible.
Prove writer isolation and durable identity in the deployment review.

No observer may seal what it sees. No backfill from a marker, old receipt,
current filesystem or owner-entered digest. Existing installations without
an independently authenticated original record remain ineligible.

## Future observational API

Return match, mismatch or unknown with a bounded reason code, never paths,
file contents or raw receipts. A match conveys no write permission.

1. With the existing reconciliation and ABB deployment locks held in order,
   acquire a nonblocking broker snapshot barrier covering every writer and
   cleanup worker. Open existing trusted locks without creation. Review lock
   ordering against accept, publication, archive and cleanup. Missing locks,
   contention or an uncoordinated writer yield unknown.
2. Validate the trusted directory, ownership, file identity, strict schema
   and uniqueness. Read current and historical receipts without finalizing,
   repairing, archiving or launching anything. Resolve an archive only when
   its original digest and identity match. Require one matching terminal
   success. Any pending cleanup, ambiguous receipt, revocation, running
   worker, missing seal or incomplete enumeration yields unknown.
3. Under the same barrier, verify both repository heads, installed pointer,
   marker, process identity, live health, pinned recipe, receipt binding
   and independently measured bytes. Re-read identities before returning.
   Drift during observation yields unknown. Stable conflicting evidence
   yields mismatch. Neither outcome may proceed.
4. Before implementation approval test physical file races, lock contention,
   duplicate keys, interrupted writes and archive substitution in a disposable
   system. Verify that the observer creates no locks and changes no receipt,
   journal, inode or timestamp. The synthetic model does not exercise those
   filesystem guarantees.

## Separate rollout gates

A repository merge can deliver reviewed source and tests. Installation of
the trusted writer and observer and creation of a genuine activation record
require separately authorized rollout. Only then consider a manual,
owner-bound, single-use, expiring repair request with independent readback,
scope checks, crash journal, rollback and durable receipt. No service changes,
upgrades or general command execution belong in that lane. Test it through
the official entry point in isolation before consumer cutover.
