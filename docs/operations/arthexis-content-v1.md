# Arthexis installed content v1

This is an opt-in Linux library and local read-only observer. Nothing in
the installer, staging allowlist, deployment admission, recovery workflow,
broker protocol or service startup calls it. Merging it leaves existing
releases and receipts unchanged. There is no writer CLI, automatic enrollment
or permission to repair anything. Keep the existing deployment path until a
separately reviewed integration is operational.

## Independent lab check

From the repository root on Linux run

```sh
python3 -I -B -m unittest discover -s tests/deployment -p test_arthexis_content.py -v
```

The tests use disposable regular files, directory descriptors, real flock
contention and synthetic receipt data. The CLI test replaces the host
directory binding with this lab. The bridge and interpreter stand-ins are
bytes only. Faults include EIO at the last directory sync of each publication,
a transient pending claim, changed receipts, incomplete failure history and
four real child-process SIGKILL points through snapshot exit. The CLI test
uses a real sealed Linux memfd with the descriptor number relocated.
No application code from the measured release is imported.

## Trust and lifecycle

A future trusted local adapter must supply the node, authorized source and
recipe revisions, deployment request and declaration digest from independently
verified deployment inputs. The observer never derives expectations from a
candidate. The trusted boundary includes the root writer, host kernel,
filesystem, clock and broker's reporting of successful cleanup. Hashes
detect change relative to protected records. They are not signatures or
proof against a compromised host.

Use the fixed `installed(pin)` descriptor context or equivalent prevalidated
local descriptors. Production ownership is root for releases and the new
private evidence store, ubuntu for the private broker and owner locks.
The test harness alone supplies a different owner UID. The future adapter
must provision the private store independently, validate the active pointer,
both repository heads, package identity, health, worker and lock ownership
and exclude mutations for the entire installation. Never take a claim or
path from untrusted workflow data. No such adapter is installed by this PR.

1. In the new-release branch under the installer and owner locks, call
   `begin_new()` before creating the release directory. Require a matching
   running request and activating cleanup record. Existing directories and
   prior intent files block enrollment.
2. After all final writes and before returning from the same activation,
   call `capture_new()`. The fresh completion marker must match the revision.
   Both broker records must still match their original byte digests.
3. After the installer, broker cleanup and owner locks have been released,
   a trusted supervisor can separately call `finalize()`. It acquires locks
   itself, verifies the candidate, repeated measurement, terminal success,
   health, cleanup and exact current status. Under the same locks it syncs a
   provisional .seal, rechecks the broker snapshot and syncs a .commit binding
   the seal and a fresh random 32-byte witness. It reopens and verifies the
   entire chain, including two more measurements, before leaving the snapshot.
   Only normal return after all context exits hands the witness to the caller.
4. The trusted supervisor must durably record this successful return in an
   independent protected transactional journal keyed by the full binding.
   Use a single attempt recorded before invoking finalize. Require positive
   acknowledgment of the transaction before serving the witness. On error,
   interruption, missing acknowledgment or ambiguous recovery, quarantine the
   attempt and withhold the witness. Never infer completion from local files,
   delete remnants to retry, recover a witness from a traceback, log it or
   backfill a historical deployment. No journal adapter ships in this change.
   Without a trusted handoff the observer always returns unknown.
5. Only `observe` is exposed via the local command. It cannot issue evidence,
   install, recover, select a filesystem root or call a provider. The
   intended invocation for a separately installed trusted copy is

```sh
python3 -I -B arthexis_content.py observe --revision "$REV" \
  --recipe-revision "$REMOTE_REV" --request-id "$RID" \
  --declaration-sha256 "$DECLARATION_SHA256"
```

The supervisor must pass the exact 32 raw bytes in an inherited anonymous
Linux memfd at descriptor 3, sealed against writing, shrinking, growing and
further seal changes. No secrets in arguments, environment or stdout.
Library callers supply the same bytes to `observe(witness)`.
Run in the existing trusted context only. It never elevates privileges.
The fixed binding checks root execution, ocpp-abb-1 identity and ubuntu home.
Output is a JSON object with schema `arthexis-installed-content/v1` and result
`match` (exit 0), `mismatch` (1, stable different supported content), or
`unknown` (3, absent, incomplete, unsupported, ambiguous or changing evidence).
Invalid command syntax exits 2. A match covers the named release and recorded
success only. It is not current runtime health, an assertion that the
release is still active, or authorization for any operation.

## Exact record format

All records are separate files under `/var/lib/arthexis-content-v1`, created
0400 with exclusive, synced staging, no-replace hard-link publication and
directory fsync. Incomplete staging or extra links block observation.
Canonical JSON uses Python sorted string keys, ASCII escaping, comma and
colon separators without spaces, no NaN or trailing newline. Digests are
lowercase SHA-256 of exact bytes. All records have these common fields

- `schema` = `arthexis-installed-content/v1`, `application` = `arthexis`,
  `node`, `revision` and `recipe_revision` (40 lowercase hex each),
  `request_id` (32 lowercase hex), `declaration_sha256` (64 lowercase hex).
- Except on .commit, `started_at`, `worker_at` and `activation_at` are the original UTC (T separator, optional 1–6 fractional digits, Z or +00:00)
  timestamps from the broker. The final receipt must preserve all three.

Additional exact fields per request ID

| Suffix | Fields beyond common fields |
|---|---|
| .intent | running_sha256 and pending_sha256 over the activating request and cleanup files |
| .candidate | intent_sha256, content_sha256, measured_at (UTC, between activation and verification) |
| .seal | All candidate fields plus candidate_sha256 and receipt_sha256 over the original terminal request file |
| .commit | Identity fields only plus seal_sha256 and witness_sha256 over the exact seal bytes and raw witness respectively |

The private witness is never written to the local evidence store. Even a
complete visible .commit can precede a failed directory sync or lock exit.
The previous draft's unconfirmed seals remain ineligible. The on-disk format
is pre-release. Publication assumes a trusted local Linux filesystem, honest
flushes through the storage controller, functional directory fsync and a
trusted supervisor that protects process memory, crash dumps and its journal.
SIGKILL exercises process loss only. These tests cannot certify power-loss
behavior, detect a lying device or exclude privileged rollback. A crash
after the supervisor has durably acknowledged success is a completed
transaction. Ambiguity at any earlier boundary must yield unknown.

The terminal receipt must be a single verified success with the exact
installed revision, integer exit code zero, health and cleanup true and
ordered timestamps. The current status and request bytes must match. The
seal binds those bytes including formatting. No broker schema extension.
Old receipts remain readable by the existing broker. They cannot create
new evidence. An unrelated archived request is accepted only after verifying
the archive digest, consent digest format, original success and exact stub. An archived target,
orphan archive, superseded status, legacy record without required evidence,
any failed receipt or duplicate successful target yields unknown. This strict
profile validates every request and status against the complete successful
terminal schema. Failure records can omit observation and verification.
Their presence blocks this optional observer even for unrelated requests.
Do not prune history to gain eligibility. Existing recovery is unchanged.

## Measurement and concurrency limits

Hash the entire source directory including .venv with SHA-256 initialized
with ASCII schema and a NUL byte. Emit one canonical JSON array plus LF
per object, root first (empty path), depth first in filesystem byte-name
order. Each array starts with relative UTF-8 path, full numeric mode, UID,
GID and sorted [attribute name hex, value SHA-256] pairs. Append size and
content SHA-256 for files. Include empty directories. Require an executable
bridge, regular executable .venv/bin/python and a nonempty site package.
Maximum 64 levels, 250000 entries, 8 GiB. No links, mount transitions,
special files, set-ID, non-owner writes or untrusted ownership. Neither
system libraries nor files outside source are measured.

**Deployment prerequisite:** normal venv creation commonly creates symlinks.
The current recipe is not certified for this profile. A future installer
must provide a verified link-free layout, including any lib64 alias, or a
separate reviewed schema for safe links and external dependencies. Keep
mutable caches outside the measured tree. Never convert an existing
installation in place to make it eligible.

The observer opens existing descriptors only, no-follow, no-atime, read-only.
It takes nonblocking exclusive locks on arthexis-main-reconcile.lock,
ocpp-abb-1-deploy.lock, the broker directory inode, .managed-provider.lock
and existing worker locks in lexical order. It never calls broker routines
that can finalize cleanup. Pending work or contention yields unknown.
Two receipt snapshots surround two content measurements. The observer
checks directory identity and rechecks the listing. A concurrent new claim
can use the separate SQLite admission path. This is a point observation,
not a future write fence. It never opens that ledger for writing. Before
any future repair, obtain a separately reviewed admission barrier covering
all writers and repeat all checks, including current live identity and
scope. Measure the latency and contention of the full scan in an isolated
production-like lab before scheduling any use. No automatic polls.
