# Automatic Watchtower MCP deployment

## Topology

After the protected PR CI check passes and the reviewed revision is merged to
`main`, the [backend deployment workflow](operations/backend-deployment.md)
classifies the push and selects sequential or compatible parallel execution.
GWay-001 installs its local backend. The dedicated Watchtower GitHub Actions
runner (labels `self-hosted, Linux, watchtower`) executes
`scripts/deploy-backend-watchtower.sh`, which invokes
`scripts/watchtower-auto-deploy.sh` locally.

The historical SSH installer fallback from 001 is retired. The final
independent read-only Watchtower verification still uses its existing
noninteractive, strict-host-key-checked SSH path. Other authorized SSH
operations and credentials are unchanged.

The local installer:

- accepts exactly one full lower-case hexadecimal commit SHA and checks the
  admitted protected-workflow checkout against it; copies that exact revision
  locally rather than querying or cloning a potentially newer main tip;
- requires the already provisioned and enabled MCP link and gateway, the
  existing non-root `ubuntu` operator, and unattended Ansible sudo;
- acquires the existing operator deployment lock and creates a disposable,
  clean detached checkout; it never changes the operator's development tree;
- invokes the reviewed supervised Ansible transaction under that lock,
  preserving the transition journal, service health checks, rollback and boot
  reconciliation, then applies the existing independent follow-on playbooks;
- verifies the installed MCP revision, existing service states and local OAuth
  discovery before reporting success.

This change introduces no listener, credential, permission, SSH key, WireGuard
configuration, or deployment authority.

## Failure handling and acceptance

The workflow rechecks the reviewed main SHA before installation; the pinned
installer independently refuses a different SHA. Runtime changes or an
unhealthy/missing baseline select sequential deployment. A failed 001
installation does not prevent the separately scheduled sequential Watchtower
job from being attempted; joint acceptance is skipped unless both installers
succeed. A missing dedicated Watchtower runner leaves its deployment pending,
not rerouted to 001.

Watchtower's supervised transaction retains its recovery journal and existing
rollback guards. A pending recovery must be reconciled before retry; do not
blindly rerun a failed transaction. GitHub Actions is the exclusive ordinary
production deployment authority.

After a merge, require the exact main SHA in the deployment receipts:

1. Successful 001 deployment and health verification.
2. Successful dedicated Watchtower job, including
   `watchtower_mcp_revision=<sha>` and local OAuth verification.
3. Successful independent joint verification of both active revisions and
   authenticated mobile Feed.

Healthy unchanged services should not be restarted on idempotent convergence.
The existing isolated fixtures exercise failure/recovery without intentionally
breaking production. A healthy gateway alone does not prove that all
follow-on playbooks completed.
