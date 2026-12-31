# Opt-in Arthexis content supervisor v1

Review with [the underlying content profile](arthexis-content-v1.md).
This library supplies the live supervisor side of the journal contract.
There is no service, provisioning, writer CLI, workflow, installer call,
admission change or path to repair. Merging does not enroll anything.

## Activation contract

The future local owner must maintain one isolated, non-forking trusted
process throughout an authorized **new** installation. Give it verified
descriptors and pins for Evidence, a separately provisioned private journal
directory FD and a dedicated external random 32-byte HMAC key. Provision
a root-owned 0700 journal outside the release, broker, locks and evidence
trees with trusted immutable ancestry. The caller must pin these paths and
exclude competing changes for their lifetime. Never grant the installer or
workflow access to the key, witness, memory, dumps or inherited descriptors.
No key material is provided by the repository.

1. Construct `Supervisor(evidence, journal_fd, key)` once. Under existing
   activation locks during broker preflight/activating, call `begin_new()`
   before creating the release. This consumes the request ID with an
   exclusive synced attempt before the content intent. Existing releases,
   journal records or ambiguous staging cannot be adopted.
2. Under those same locks call `capture_new()` after final writes. Release
   installer locks normally. Leave the broker responsible for verification,
   kernel cleanup and terminal status publication.
3. Only after cleanup and release of the owner locks call `finish()` once.
   It receives the private witness only on normal return from finalize,
   reacquires the content snapshot locks, verifies the same intent,
   candidate, exact successful receipt and commit, publishes the completion,
   verifies its bytes and repeats the full inspection under those locks.
   Normal return retains an in-memory acknowledgment. Failures propagate
   to the adapter, which must isolate them from deployment and recovery.
   Never retry or delete remnants to regain eligibility.
4. `observe()` revalidates the live session, records and content. It passes
   the raw witness through a short-lived sealed CLOEXEC memfd to the v1
   descriptor reader and observer in process. It returns match or unknown.
   Any mismatch, lock conflict, missing record, process restart or other
   uncertainty quarantines this session. No persistent resume API exists.
   The lower-level CLI still distinguishes mismatch. No observer result
   authorizes an operation.

The adapter must coordinate the existing separate installer and broker
lifetimes. Do not hold an opened directory context expecting unchanged
metadata across planned writes. Revalidate pinned roots at each boundary.
No supported IPC, service installation, active-pointer verification, live
health gate or deployment authorization is introduced here.

## Independent journal

Each request owns two exclusive 0400 canonical JSON files in the journal.
Use v1 content publication semantics (file and directory fsync, exclusive
link, no replacement). Each envelope has exactly payload and hmac_sha256,
the lowercase HMAC-SHA256 over canonical payload bytes with the external
key. Both payloads contain schema `arthexis-supervisor/v1`, event, full
content v1 binding and attempt (32 random bytes as lowercase hex).

- `RID.attempt` uses event attempt.
- `RID.completion` uses event completion and adds attempt_sha256 over the
  complete attempt envelope plus intent_sha256, candidate_sha256,
  receipt_sha256, seal_sha256, commit_sha256 and witness_sha256 over the
  corresponding original bytes. Neither key nor witness is persisted.

An authenticated completion records a successful finalize return. Its
visibility alone cannot prove durable acknowledgment. Even a correct file
left by SIGKILL or an ambiguous final directory sync is ineligible without
the original live acknowledgment. Preserve it for independent review.
Restart deliberately loses availability. Checking HMAC offline establishes
record authenticity within the key trust boundary only. Never reconstruct
a session from a file. Assume trusted local kernel, clock, lock discipline,
honest storage flushes, protected process memory and no privileged rollback.
A separate directory is logical isolation, not protection against host loss.
No Python memory erasure guarantee. The supervisor shares the underlying
snapshot limits, including the separate broker admission ledger, rejection
of any failed history, and repeated full scans. Measure latency before use.

## Offline validation

From the repository root in a Linux test environment with repo dependencies

```sh
python3 -I -B -m unittest discover -s tests/deployment -p 'test_arthexis*.py' -v
```

The broker test drives its real terminal writer under the provider lock
with synthetic binding, staged observation and mocked kernel cleanup.
The forked CLI test uses descriptor 3 and disposable roots. The kill test
interrupts a child after durable publication. These are process faults,
not power-loss tests. A new disposable stdlib venv uses copied binaries
without pip and drops only its newly created lib64 alias before measurement.
It checks owner and link counts, compares the copied interpreter bytes to
the base executable and strips unsafe modes in that temporary tree.
The profile still rejects all symlinks. No production recipe or existing
venv is changed. This does not qualify native packages, system libraries,
the deployed interpreter, or a live ABB host.
