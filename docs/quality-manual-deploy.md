# Manual quality deployments on gway-004

This change requires an owner-managed bootstrap. A node whose discovery lists
only AgentOps cannot install this update through node_deploy. Watchtower
metadata and the legacy manual recipe allowlist cannot provision a checkout.
Use the existing local owner installation process for a reviewed Remote
release first. Verify the running executor package and connectivity after the
owner handoff. Stop if no approved owner provisioning channel is available.
Do not run a shell on Watchtower.

## Register one reviewed revision

The owner stages the reviewed main commit as a clean checkout in
`/home/arthe/.local/share/<repository>/checkouts/<40-character commit>`
with the exact HTTPS GitHub origin including .git and executable quality-deploy
and deploy.sh. Use the independent SHA-256 of quality-deploy from the reviewed
commit. Never derive the expected digest from the target host.

| Application | Repository | Conditions |
| --- | --- | --- |
| gway_remote | gway-remote | Local profile and existing owner permissions |
| ocpp | ocpp-csms | Qualified idle on-demand Discover, no public exposure |
| ocpp_reports | ocpp-reports | Existing satellite only |

On the appliance, the authorized owner runs the Remote playbook
`ansible/playbooks/quality-registration.yml` with localhost inventory,
local connection and extra variables `quality_application`, `quality_revision`
and `quality_runner_sha256`. The default validates without publishing. After
review, the same invocation with `quality_apply=true` publishes only that
root-owned .deployment file in /etc/gway-mcp-providers. Repeat for a new target
revision. The installer neither fetches code nor grants sudo rights. The files
are separate from tool manifests and cannot register callable MCP tools.

## Operator acceptance

Require gway-004 identity, live contact, healthy resources, a maintenance
window and zero active transactions. Check node_deploy_discovery and
node_deploy_preview for the application and exact reviewed SHA. A preview
confirms the pin and runner digest only. Execution rechecks Git and owner
preconditions. Stop for mismatches, an unqualified Discover installation,
a busy charger, conflicting declarations or missing permissions.

Dispatch one node_deploy at a time with that revision binding. Poll the same
request ID, verify the receipt, installed revision, service health and CSMS
transaction evidence before proceeding. Never retry an uncertain handoff.
No automated scheduling or network migration is part of this path.
