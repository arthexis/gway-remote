# Watchtower supervised runtime recovery

Supersedes the timer design in #1038; acceptance tracked by #1039. Reconcile #1032 against the existing preparation compensation implementation.

Ansible remains the orchestrator. Stage immutable releases before admission; submit the critical transaction to a bounded local systemd service and observe its durable outcome. The transaction must own the existing deployment lock for its complete lifetime. Do not hold a controller-owned lock while waiting for a service that needs it.

Reuse the existing transition journal, token, runtime lock, release digests, unit snapshots, gate membership and receipts. No second admission authority. A lost controller acknowledgement is not permission to replay a transaction.

Failure cleanup must distinguish prepared, compatible, frozen and verified states. Prepared recovery uses existing verified original-runtime compensation. Frozen recovery must restore the original pointer and durable unit bytes, verify service identities and gateway/OAuth health, then finish with the original token. Verified recovery must reconcile the selected revision without reacquiring released fences. Unknown state or surviving lock owner defers without mutation.

Use bounded systemd lifecycle cleanup and a journal-conditioned boot reconciliation service, not a recurring timer. Boot ordering must allow required original services to become healthy before releasing admission. No automatic activation in this increment.

## Acceptance

- Isolated systemd fixture: controller disconnect, transaction termination, timeout, interrupted rollback, reboot, repeated reconciliation and competing deployment.
- Verify unchanged historical receipts, exact archived journal digest, original or verified selected revision, service health and gate ownership.
- Unknown evidence must preserve fences and journal. No production credentials, hosts, ledgers or deployment.
- Do not merge until exact-head CI and isolated lifecycle acceptance are complete.
