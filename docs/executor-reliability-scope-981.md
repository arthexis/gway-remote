# Executor reliability scope and acceptance (#981)

The physical current/previous slot exchange and stable relay launcher transition are deferred to #987. The research branch preserves the complete experimental tree at b6dbfdca5c7faec860dccd9fa3ed8cad8fc60082 (CI #3846). This change restores the pre-slot tree 1532c7abfbffe650bd6db5d80128d95fb016bb76 (CI #3774) without rewriting history. No change to ordinary relay SSH/sudo policy, and no physical slot activation path in this PR.

## Retained

- EOF is not process exit; bounded monotonic deadline and cancellation remain enforced.
- Durable stage versus public terminal receipt; exact cgroup/boot evidence, no replay, capacity held until cleanup confirmed, conservative unknown on missing outcome.
- Disabled-by-default negotiated standard/extended profiles (300/900 seconds); legacy 60-second budget unchanged, no installed policy or transport change.
- Durable dispatch expiry, correlation, periodic admission fairness, schema stamp and worker-startup optimizations; no weakening of SQLite durability or authorization.
- Existing immutable archive paths and ledger admission fences, version-aware downgrade helper, guarded identity/Watchtower journals; isolated receipt migration remains not wired. These protections address mixed-version ledger correctness independently of physical slot exchange. Unsupported rollback must fail closed; do not bypass a pending journal or discard uncertain receipts.

## Acceptance boundaries

Prior exact-revision tests include real transient user-systemd cgroup cleanup, SIGKILL before/after stage/publication, cross-version subprocesses, controlled saturation, temporary TLS/bridge acceptance, and instrumented admission benchmarks. See #981 phase reports 4–16. CI for the new head is required even though the source tree returns to the prior tested baseline. Green CI is not a live privileged upgrade/rollback test, power-loss proof, or external HTTPS profile acceptance. Actual 300/900-second soak requires separate authorized conditions; do not exceed the installed outer execution cap, activate profiles, or deploy to obtain it. No live service or production ledger modifications in this PR. Keep outstanding acceptance visible rather than claiming completion.
