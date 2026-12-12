# Arthexis automatic deployment to ABB

The owner authorizes automatic reconciliation of Arthexis main on
ocpp-abb-1. Arthexis runs quality, package, compatibility and secret scan
on GitHub-hosted runners for each main push. GWay's main-only workflow
runs every five minutes (GitHub scheduling is best effort), or on an
owner manual dispatch. It admits only the current exact SHA with all
four successful push workflows. A newer main supersedes an older one;
the workflow does not install stale intermediate revisions.

The deployment lane runs only on the existing gway-001 trusted runner.
No Arthexis source executes on the bastion. The pinned ABB SSH owner
route stages only the Arthexis pin, preserving the existing Reports
declaration even when its upstream changes. Existing shared locks,
root-owned recipes and the node-local durable deployment broker remain
authoritative. The request ID is deterministic per SHA; failed or
uncertain receipts are never automatically replayed. Check the receipt,
activation journal and active release before any manual recovery.

Already-active healthy revisions are no-ops. A successful rollout
requires exact activation, local health and unchanged OCPP service
process identities. The canonical activation recipe provides a SQLite
backup and rollback; a pending activation blocks subsequent automation.
No DNS, ingress, runner registration, provider activation or new secrets.
