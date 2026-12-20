# GWay Remote Ansible deployment profiles

P3.1 (#1125) separates the task composition without defining a new target,
authority, runtime account, service or installer. It retains the existing
hostname and opt-in conditions, live lock/receipt boundaries and phase order.
A profile describes the reviewed entrypoint, not a new user-selectable
extra variable that grants provisioning or execution.

| Profile | Reviewed entrypoint | Scope and activation |
| --- | --- | --- |
| Common Remote core | `ansible/playbook.yml` → `gway_remote` | Operator/CLI preconditions, directories and inventory, immutable package and CLI, runner status and inspection-policy verification. `gway_remote_minimal_bootstrap=true` skips appliance auxiliary infrastructure; it does not skip the managed receiver or override existing provider opt-ins. |
| Managed receiver | Same role, existing `^gway-[0-9]+$` guards | Resolve the protected executor identity before provisioning, retain concurrency policy and existing-identity preparation before guarded package activation, select identity, converge private receipts, verify the worker, and prepare restricted SSH only with the existing explicit opt-in. |
| 001 controller | Same core and managed receiver, controller policy only for `gway-001`; `playbooks/gway001-mcp-runtime.yml` for isolated MCP | Canonical 001 inventory supplies AgentOps policy; explicit provider provisioning stays opt-in. The separate controller MCP play requires local identity, exact revision, operator and existing runtime; the deployment wrapper retains the lock and authenticated acceptance. |
| Watchtower | `playbooks/watchtower-mcp.yml` via the dedicated runner and supervised transaction | Existing host provisioning and exact revision preflight, journal-bound staging/activation, independent gateway and OAuth verification and compensation. Neither the appliance auxiliary phase nor the ABB relay is included. |
| ABB receiver | `ansible/abb-relay.yml` | Separate local-only provisioning with exact host, user and explicit authorization; verify WireGuard, existing policy and journal, install only the bounded receiver and restricted relay, validate policy and write the protected completion receipt. Never includes the appliance role or writes its generic deployment policy. |

## Common role composition

`ansible/roles/gway_remote/tasks/main.yml` uses static sibling task imports.
Ansible expands the actual tasks before execution; no additional profile
selection facts or extra variables are introduced.

1. `receiver-preflight.yml`: read the existing selected identity and prepare
   dormant executor prerequisites only on managed GWay nodes.
2. `core-prepare.yml`: validate the runner, inspect the CLI, prepare common
   directories and inventory. It imports `receiver-policy.yml` at the existing
   point for the bounded concurrency policy.
3. `core-package.yml`: imports `receiver-preactivation.yml` to validate and
   prepare a pre-existing identity before guarded immutable package activation.
4. `controller-policy.yml`: bind the canonical 001-only policy.
   `provider-policy.yml`: converge only explicitly supplied provider settings.
5. `receiver-activate.yml`: guarded identity/receipt convergence and worker
   verification before the optional restricted relay.
6. `core-cli.yml`: copy the existing artifacts and install the verified CLI
   only when the existing comparison or repair conditions require it.
7. `core-verify.yml`: check installed CLI status and packaged inspection
   inventory before any ordinary auxiliary convergence.
8. `appliance-auxiliary.yml`: keep the existing minimal-bootstrap exclusion
   and all component-specific conditions. Capability-specific isolation
   remains P3.3; executor deduplication remains P3.2.

The preflight/prepare labels deliberately do not imply that every task is
read-only: existing prerequisite convergence can write before package
activation. This is not a change to stage-only or check mode semantics.
Watchtower and ABB already have independent preflight, activation and
verification in their dedicated playbooks; their transaction and compensation
order is unchanged. Further Watchtower task extraction belongs to P3.4,
and inventory policy changes to P3.5.

CI checks both supported Ansible versions, evaluates the real profile guards
in disposable local debug-only plays, and verifies that static phase imports
retain the original order. These checks do not prove production convergence.
