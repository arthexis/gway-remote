# GWay Remote Ansible deployment profiles

P3.1 (#1125) separates the task composition without defining a new target,
authority, runtime account, service or installer. It retains the existing
hostname and opt-in conditions, live lock/receipt boundaries and phase order.
A profile describes the reviewed entrypoint, not a new user-selectable
extra variable that grants provisioning or execution.

| Profile | Reviewed entrypoint | Scope and activation |
| --- | --- | --- |
| Common Remote core | `ansible/playbook.yml` → `gway_remote` | Operator/CLI preconditions, directories and inventory, immutable package and CLI, runner status and inspection-policy verification. `gway_remote_minimal_bootstrap=true` skips appliance auxiliary infrastructure; it does not skip the managed receiver or override existing provider opt-ins. |
| Managed receiver | Same role, existing `^gway-[0-9]+$` guards | Resolve the protected executor identity before provisioning, retain concurrency policy, bind only a new identity and converge selected-account prerequisites once before guarded package activation, verify the unchanged identity, converge private receipts, verify the worker, and prepare restricted SSH only with the existing explicit opt-in. |
| 001 controller | Same core and managed receiver, controller policy only for `gway-001`; `playbooks/gway001-mcp-runtime.yml` for isolated MCP | Canonical 001 inventory supplies AgentOps policy; explicit provider provisioning stays opt-in. The separate controller MCP play requires local identity, exact revision, operator and existing runtime; the deployment wrapper retains the lock and authenticated acceptance. |
| Watchtower | `playbooks/watchtower-mcp.yml` via the dedicated runner and supervised transaction | Existing host provisioning and exact revision preflight, journal-bound staging/activation, independent gateway and OAuth verification and compensation. Neither the appliance auxiliary phase nor the ABB relay is included. |
| ABB receiver | `ansible/abb-relay.yml` | Separate local-only provisioning with exact host, user and explicit authorization; verify WireGuard, existing policy and journal, install only the bounded receiver and restricted relay, validate policy and write the protected completion receipt. Never includes the appliance role or writes its generic deployment policy. |

## Common role composition

`ansible/roles/gway_remote/tasks/main.yml` uses static sibling task imports.
Ansible expands the actual tasks before execution; no additional profile
selection facts or extra variables are introduced.

1. `receiver-preflight.yml`: resolve the effective account once and verify an
   existing restricted relay on managed GWay nodes. No identity writes.
2. `core-prepare.yml`: validate the runner, inspect the CLI, prepare common
   directories and inventory. It imports `receiver-policy.yml` at the existing
   point for the bounded concurrency policy.
3. `core-package.yml`: imports `receiver-preactivation.yml` to validate and
   bind a new root-owned policy (never overwrite an existing policy) and
   prepare the selected account once before guarded immutable package activation.
4. `controller-policy.yml`: bind the canonical 001-only policy.
   `provider-policy.yml`: converge only explicitly supplied provider settings.
5. `receiver-activate.yml`: unchanged-identity/receipt convergence and worker
   verification before the optional restricted relay.
6. `core-cli.yml`: copy the existing artifacts and install the verified CLI
   only when the existing comparison or repair conditions require it.
7. `core-verify.yml`: check installed CLI status and packaged inspection
   inventory before any ordinary auxiliary convergence.
8. `appliance-auxiliary.yml`: keep the existing minimal-bootstrap exclusion
   and all component-specific conditions.

The preflight selection is read-only; preparation can write before package
activation. This is not a change to stage-only or check mode semantics.
Watchtower and ABB already have independent preflight, activation and
verification in their dedicated playbooks; their transaction and compensation
order is unchanged. Further Watchtower task extraction belongs to P3.4,
and inventory policy changes to P3.5.

CI checks both supported Ansible versions, evaluates the real profile guards
in disposable local debug-only plays, and verifies that static phase imports
retain the original order. These checks do not prove production convergence.

## Ordinary executor provisioning (P3.2)

- A protected persisted choice wins over the installer. Legacy evidence with
  no policy selects the existing legacy account; an unbound installed receiver
  without trustworthy identity evidence requires explicit review.
- A new protected policy is created before package activation, under the same
  lock used by package installation and explicit cutover. The guarded package
  installer requires that same selected account; it cannot fall back to
  another account or proceed without the protected policy.
- The selected account's manager, runtime ACL, bus, private ledger directory
  and shared guide are prepared once. A clean operator receiver does not create
  a dormant `gway-exec` account; retain existing legacy/rollback accounts and
  the 001-only isolated reader. Enrollment similarly omits unnecessary legacy
  account preparation. This does not delete accounts, ledgers or fences.
- Ordinary provisioning attests existing restricted SSH identity, rejects
  overrides that require migration and refuses pending/inconsistent migration
  journals. It never calls the two-ledger cutover transaction or changes the
  relay identity. The dedicated explicitly authorized ABB cutover retains its
  existing transaction, compensation and selected-account preparation.
- Package guard, runtime profiles (#981), remote-only role exclusion (#641),
  and root-owned policy and ledger boundaries remain in force. A stranded
  migration or identity mismatch is a recovery task, not an ordinary redeploy.


## Auxiliary components (P3.3)

The full-appliance recipe is a fixed composition, not a new enable flag or
new provider grant. Minimal bootstrap never enters these four recipes.

| Component recipe | Existing admission and behavior |
| --- | --- |
| `auxiliary-sound.yml` | Existing local full-appliance operator only; fixed root-owned promotion helper and unchanged narrow sudo rule. No sound service activation or new host grants. |
| `auxiliary-github-health.yml` | Full appliance only; install existing rendered units, enable timer only with private, owner-validated token; otherwise stop and disable it. |
| `auxiliary-runner-watchdog.yml` | Full appliance on gway-001 only; alert-only timer starts after scoped preflight with private configuration. |
| `auxiliary-webos.yml` | Full appliance on gway-001 only; retain on-demand service and verify ownership before retiring old timer. |
| `wayvnc-integration.yml` | Within existing receiver preparation (including remote-only and explicit ABB cutover); vendor controller presence gates installation/activation, existing managed cleanup remains. Runtime mode/ACL and user-bus safety checks remain mandatory in selected-account preparation even without the vendor capability. |
| `controller-agentops-policy.yml` | The existing committed gway-001 policy only; non-controller AgentOps runtime/repository variables fail before writes. Generic MCP registration is still an independent explicit opt-in. |

The separation preserves activation order, existing health credential checks,
restart predicates and pending recovery receipt for WayVNC, and webOS ownership
checks. It adds no daemons, inventory admission, new sudo surface, credentials or
automatic AgentOps execution. Host-specific inventory normalization remains P3.5.
