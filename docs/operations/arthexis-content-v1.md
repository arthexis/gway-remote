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
bytes only. No application code from the measured release is imported.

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
   health, cleanup and exact current status. Never retry an interrupted
   publication automatically. Preserve any pending or conflicting evidence
   for independent operator review. A candidate alone yields unknown.
4. Only `observe` is exposed via the local command. It cannot issue evidence,
   install, recover, select a filesystem root or call a provider. The
   intended invocation for a separately installed trusted copy is

```sh
python3 -I -B arthexis_content.py observe --revision "$REV" \
  --recipe-revision "$REMOTE_REV" --request-id "$RID" \
  --declaration-sha256 "$DECLARATION_SHA256"
```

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
- `started_at`, `worker_at` and `activation_at` are the original timezone-aware
  timestamps from the broker. The final receipt must preserve all three.

Additional exact fields per request ID

| Suffix | Fields beyond common fields |
|---|---|
| .intent | running_sha256 and pending_sha256 over the activating request and cleanup files |
| .candidate | intent_sha256, content_sha256, measured_at (UTC, between activation and verification) |
| .seal | All candidate fields plus candidate_sha256 and receipt_sha256 over the original terminal request file |

The terminal receipt must be a single verified success with the exact
installed revision, integer exit code zero, health and cleanup true and
ordered timestamps. The current status and request bytes must match. The
seal binds those bytes including formatting. No broker schema extension.
Old receipts remain readable by the existing broker. They cannot create
new evidence. An unrelated archived request is accepted only after verifying
the archive digest, original success and exact stub. An archived target,
orphan archive, superseded status, legacy record without required evidence,
unverified failure or duplicate successful target yields unknown.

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
