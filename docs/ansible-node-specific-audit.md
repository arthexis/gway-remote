# Node-specific Ansible audit

## Ordinary appliance role

`deploy.sh` uses a transient local inventory. Before the first write,
`ansible/roles/gway_remote/tasks/core-prepare.yml` reads the controller and quality
host lists from `ansible/inventory/deployment.yml` and checks both against the
approved singletons. A different membership fails the play. A change in
authority requires review of the inventory, admission check and profile tests.

| Host | Deployment policy and exceptions |
| --- | --- |
| gway-001 | Sole controller. Keep its explicit repository lists, AgentOps workspace and executable, runner watchdog, on-demand webOS service and isolated file reader. The old retry timer stays retired. |
| gway-002 and gway-005 | Production receivers with empty generic deployment lists. No controller or quality permissions. |
| gway-003 and gway-006 | Absent from the deployment inventory. Matching the receiver hostname pattern grants neither repository access nor enrollment. |
| gway-004 | Only quality inspection target. The packaged inventory must allow inspection and deny managed repository writes. |
| ocpp-abb-1 | Empty generic deployment list. Only the separate pinned ABB broker lists Arthexis and OCPP Reports. The named relay requires explicit opt-in and its existing user. |

`controller-policy.yml` reads the admitted host's AgentOps fields.
`provider-policy.yml` rejects controller policy on other hosts. Generic MCP
source staging still requires explicit selection. The auxiliary recipes use
the same controller membership for watchdog and webOS. GitHub Health token,
sound, minimal bootstrap and WayVNC checks remain independent.

The node-local executor policy owns identity and migration. The inventory's
pilot user cannot select an executor. Receiver preparation and convergence
retain the controller's isolated reader exception. Relay provisioning still
requires transport opt-in and a public key. Enrollment, attestation, execution
and Watchtower activation remain separate decisions.

## Dedicated operations

- `node-exec-select.yml`, `node-exec-relay.yml` and `abb-relay.yml` keep the
  explicit cutover and named-host checks outside ordinary profile selection.
- `playbooks/watchtower-mcp.yml` retains the supervised transaction and rescue
  boundary. Fixed tasks under `playbooks/tasks/watchtower/` snapshot units,
  converge the export and services, probe both listeners, and compensate on
  failure. OAuth issuer and PKCE checks are required. The separate Feed and
  Odoo plays share snapshot, validation, reload and restoration tasks while
  retaining distinct route markers, ingress rules and duplicate checks.
- `playbooks/adopt-wireguard-peer.yml` embeds an existing managed-peer marker.
  Changing it without migration can duplicate or replace a live peer.
- `playbooks/mcp-source-policy-rollout.yml`, `playbooks/mcp-source-policy-backend.yml`,
  `playbooks/gway001-mcp-runtime.yml` and `provision-mcp-file-exports.yml`
  remain bounded workflows with independent identity and authorization gates.

The profile and auxiliary tests in `tests/deployment/test_*profiles_1125.py`
exercise the guards with disposable local inventories. They do not deploy to
the named devices.
