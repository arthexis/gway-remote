# GWay Remote operator commands

This is the current operator entry point. Run registration commands **on Watchtower** with `sudo`. This document describes the current implementation, not planned features.

## Generate a satellite bootstrap URL

```sh
sudo gway-remote register ocpp-abb-1
sudo gway-remote register status
sudo gway-remote register revoke <session-id>
```

`register` reads the root-owned `/etc/gway-remote/watchtower.json` settings (override with `--settings PATH`). It generates a short-lived HTTPS bearer bootstrap URL and prints a command of the form `curl -fsSL '<bootstrap-url>' | sudo sh`. The default validity is 15 minutes; `--minutes N` accepts 1–60. `--replace` authorizes replacing an existing registration; `--repair` is for host-identity repair. Do not use these flags for a fresh host.

**Keep the generated URL private.** It is a bearer credential; do not paste it into issues, chats, logs, or screenshots. Run the printed command on the intended new host after verifying its OS, existing WireGuard configuration, and trusted HTTPS origin. See [satellite bootstrap](wireguard-satellite-bootstrap.md).

**Node names:** registration accepts existing `gway-NNN` IDs and lowercase hyphenated host IDs such as `ocpp-abb-1`. The same validator is used by enrollment and attestation. Use the actual intended host identity; do not invent an alias.

## Low-level Watchtower administration

`gway-remote watchtower` is the lower-level administrative interface; it is **not** the preferred shortcut for issuing bootstrap URLs. It accepts an action and explicit infrastructure settings. For example:

```sh
sudo gway-remote watchtower register --device gway-006 \
  --ledger <ledger-path> --network <approved-cidr> --gateway <gateway-ip> \
  --public-url https://register.gelectriic.com
```

The low-level `watchtower invite` action issues an invitation record, **not** the ready-to-run bootstrap URL. Use the top-level `register` command when Watchtower's operator settings are provisioned. Other actions include `status`, `bootstrap-status`, `revoke-bootstrap`, `adopt` and `attest`; inspect `gway-remote watchtower --help` for their required arguments. Never guess ledger/network/gateway values from examples.

## Enrollment is not deployment authorization

A registered WireGuard node is not automatically an Ansible deployment target or an MCP executor. The canonical deployment inventory is `ansible/inventory/deployment.yml`; its `remote_managed_repositories` list controls repository scope. An empty list denies writes. The generic `deployment_policy.require_local_deployment` remains limited to `gway-001`. The distinct ABB broker path is described below. For a registered `run` deployment operation, the exact catalog key (for example `gway-lcd-sound`) and its qualified repository (`arthexis/gway-lcd-sound`) identify the same authorized target. The workflow and local inventory reject other owners, unknown targets and task/repository mismatches; the normalized key does not add a grant.

For `ocpp-abb-1`, #1021 adds a separate `abb_deployment_repositories` inventory of exactly `arthexis` and `ocpp-reports`. Generic `remote_managed_repositories` stays empty. This inventory is not itself authorization. The root-owned node policy and exact staged recipes are required; `deploy --all` must not bypass this separation. See [ABB scoped deployment eligibility](abb-scoped-deployment.md).

## Where to look

- [Satellite bootstrap](wireguard-satellite-bootstrap.md): one-time URL lifecycle, bootstrap execution, and safety
- [WireGuard enrollment](wireguard-enrollment.md): protocol history and design; some sections describe **proposed**, not implemented, functionality
- [Watchtower automatic deployment](watchtower-auto-deploy.md): **GWay Remote MCP backend** deployment to Watchtower; not an OCPP Reports customer deployment guide
- `gway_remote/__main__.py`: current CLI parser and operator command implementation
- `gway_remote/wireguard_enrollment_contract.py`: current accepted node identifier syntax
- `ansible/inventory/deployment.yml`: current management inventory and repository allowlists

## Review a node repository plan

`gway-remote node plan NODE --json` compares the installed deployment inventory
with the reviewed deployment target catalog. It reports unknown and duplicate
entries and suggested Agent Ops repository additions. Suggestions do not grant
permissions; Agent Ops admission depends on its installed version and policy.
Repositories outside the deployment catalog are reported for review, not
implicitly rejected. This is an inventory-only report: it does not contact the
node or verify enrollment, runtime, provider installation, or deployment.
Use `gway-remote node doctor NODE --json` separately for available local
enrollment and SSH pin evidence.

## Runtime execution health in MCP inventory

`execute_available` still reports enrollment, attestation, reachability and
execution eligibility, not a successful command. The live authenticated
`node_list` and `node_capabilities` interfaces additionally project
`execution_health=verified` when the existing private Watchtower receipt
ledger contains a successful terminal result for an exact `hostname` or
`id -un` probe within the previous 15 minutes, bound to the configured
pinned SSH host key. A recent terminal failed/timed-out probe is `degraded`.
Missing, stale, uncertain or inaccessible evidence remains `unverified`.

The optional `last_health_probe` contains status, time, age, a fixed source
(`request_probe` or `periodic_probe`) and `scope=node`. The probe is not
evidence of the current caller’s authorization or any individual dispatch. No
principal, command, request ID, private output or SSH credential is exposed.
Inventory reads never run remote probes or modify jobs. Success of unrelated
commands and historical receipts does not establish current execution health.
Read-only standalone enrollment inventory without the running execution
service retains the safe `unverified` default.


## Reconcile execution diagnostics

`node_exec_diagnostic` retains its execute scope and principal ownership.
It never dispatches or polls a node. When available, `ledger_state` is the
last committed local request state, not a fresh result from the worker.
A separate advisory failure observation (`status`, `stage`) may describe
an earlier attempt; it does not override the ledger state. Only proven
failure stages are stored, for up to one hour and at most 512 observations,
in an auxiliary table of the existing private execution ledger. Restart
does not discard committed observations. Missing, expired, inaccessible
or unowned evidence remains unknown; this never proves non-execution.
An opaque bridge failure does not prove a downstream failure.

Authenticated start/result observations in the existing gateway journal
use `gway_exec_observation` with the execution request ID (distinct from
the gateway-generated HTTP rejection ID), operation, phase, and an
allowlisted reported state when the returned ID matches. The journal does
not include command, principal, credentials, or raw error text.
A received event is not an admission receipt. Reconcile with the owned
ledger and proven failure evidence rather than replay an uncertain start.
