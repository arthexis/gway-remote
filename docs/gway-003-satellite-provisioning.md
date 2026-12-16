# Staged OCPP satellite: gway-003 (Audi San Pedro)

Target commissioning: 2026-12-17. This is the first isolated composition
increment of #1012; it reuses #1018/#1015 and the #641 enrollment contract.
It does not implement a new enrollment, grant, deployment service or generic
profile engine. The staging inventory is deliberately separate from the
installed deployment policy. Existing production nodes are not targets.
The explicit host allowlist must be reviewed before adding another satellite.

## Before first boot

Burn 64-bit Raspberry Pi OS with unique hostname `gway-003`, operator account,
SSH host identity and approved network access. Do not clone another node's
machine ID, WireGuard identity, SSH private keys or OCPP data. The owner selected microSD as the intended production storage for 003.
Verify the existing root and boot mounts, free space and persistence locally;
no SSD is required and the playbook never partitions or formats disks. Set the timezone to
America/Monterrey. Install Git, Ansible Core and Python >=3.11 with venv support.

From a reviewed GWay Remote checkout on the workstation, preview the profile:

```sh
ansible-playbook -i ansible/inventory/satellite-staging.yml \
  ansible/playbooks/provision-satellite.yml --limit gway-003
```

This uses the local connection and performs no installation. It is not proof
of the real node's readiness.

## Primary installation path: managed bootstrap URL

After exact-head CI and ordinary Watchtower deployment, the root operator
authorizes the named appliance and its separately authorized Collector source
in one URL issuance. If there is no staged credential, Watchtower requests the
existing source token over the private `gway-collector-enrollment` SSH route
and stages the forwarder config mode 0600 using the approved HTTPS endpoint.
The Collector owner authorizes the source in Reports and in the forced-command
allowlist. Watchtower needs a root SSH alias for the Collector's reachable
address with its host key pinned and the approved private operator identity.
The remote key must be restricted to the Reports enrollment command. Set up
that route once before commissioning. No token is created by registration.

For a new appliance, on Watchtower:

```sh
sudo gway-remote register gway-003 --profile ocpp-satellite --minutes 60
```

Use the printed command only on the selected console, as its intended local
operator. V2 pins the GWay Remote composition at
`bc3cd572fd3b21fca1bebf369387b47ef63a6d14` and the existing CSMS and Reports revisions.
The previous v1 recipe is unchanged; never relabel a v1 session. The local
script enrolls and attests the host, runs the read-only preflight and direct
owner installers with native console output, then proves possession of the
enrolled SSH host key to retrieve the source-scoped credential and existing
relay public key. It reuses the canonical restricted relay tasks with the
persisted executor identity, installs protected forwarder configuration,
verifies authenticated TLS readiness, and starts the forwarder.

Completion is separately signed. Watchtower derives a host pin from its
existing attestation, probes the forced-command limits RPC as the real
gateway account, and commits eligibility and the session receipt together.
The existing gateway reads the updated root-owned transport configuration.
A failed or expired session cannot admit execution. A prior explicit
`exec revoke` remains a hold and is never cleared by a URL.
Normal per-tool OAuth scopes, request ownership, bounded execution and
repository allowlists remain authoritative; AgentOps is not installed or
enabled. No new private key, general SSH account or grant command is needed.

For the already enrolled and locally installed 003, use the continuation
profile instead. It fetches only the pinned relay role source, preserves the
existing WireGuard configuration and host key, and does not rerun owner
installers. On Watchtower:

```sh
sudo gway-remote register gway-003 --profile ocpp-satellite-collector --minutes 60
```

Run the printed command once on 003. Confirm authenticated readiness, the
forwarder service, Watchtower execution and independent replication.
`--collector-config-stdin` remains available for an explicitly authorized
manual import. A staged credential is reused and is never silently replaced.

The managed bootstrap never activates network changes, grants repository
writes, or certifies charger routing, replication or physical reboot recovery.
A successful signed completion is not a substitute for a real scoped MCP
`node_exec hostname` / `id -un` and `node_result` acceptance.

## Recover an already enrolled 003 (failed v1 component installation only)

Use only when the owner installers did not finish. The physically recovered
003 should use the managed continuation above, not repeat installation.
After this repair is accepted by exact-head CI, run the following on 003 as
the original enrolled operator, with the charger disconnected. Verify the
Watchtower active peer and host identity separately before proceeding. Do
not delete the WireGuard config, change executor identity, manually thaw a
gate, remove a journal or grant remote execution. Use the reviewed recovery
checkout, not the earlier v1 source or its leftover temporary checkout.

```sh
work="$(mktemp -d "$HOME/gway-003-recovery.XXXXXXXX")"
git -C "$work" init
git -C "$work" remote add origin https://github.com/arthexis/gway-remote.git
git -C "$work" fetch --no-tags --depth=1 origin a83e5c6619288729a0d0a13dfbf944fb22cb80f4
git -C "$work" checkout --detach FETCH_HEAD
test "$(git -C "$work" rev-parse HEAD)" = a83e5c6619288729a0d0a13dfbf944fb22cb80f4
sudo /usr/bin/python3 -B "$work/scripts/recover-satellite-profile.py"
```

The helper verifies the existing local tunnel and original root-controlled
executor selection, runs the corrected pinned composition as that operator,
and cleans only its own isolated workspace. It does not contact the enrollment
API, acknowledge an old session, grant execution, or configure Collector
credentials. Keep the original failed session as incomplete evidence; the
Watchtower operator can revoke the exposed unused completion bearer by session
ID without revoking its active peer. Verify installed services and the
unchanged enrollment independently. A gate-journal conflict must stop recovery
for review rather than bypass the barrier.

## Local recovery / separate commissioning steps

1. Verify hostname, ARM64 OS, microSD persistence, power, and network connectivity.
   Review existing Ethernet DHCP profile and authorized Wi-Fi client profiles.
   Use the private UUID selection described in [uplink policy](nm-uplink-policy.md).
   Plan first; use the separate approved console trial, then confirm or roll
   back. No automatic network activation is performed by this profile.
2. Use the [existing bootstrap command](operator-commands.md) on Watchtower:
   `sudo gway-remote register gway-003`. Confirm whether any former registration
   exists before issuance; do not use replacement/repair implicitly. Execute
   the privately delivered command only on 003. Verify enrollment, host key,
   tunnel and runtime separately. For managed satellites use the managed URL
   above; independent enrollment alone does not grant execution or repository
   writes.
3. On the new node, as the intended non-root operator, obtain clean local
   checkouts of GWay Remote and the two pinned owner revisions listed in the
   staging inventory. From the reviewed GWay Remote checkout, run the
   shell composition only after explicit operator approval, while the
   charger is disconnected:

```sh
sh scripts/provision-satellite.sh --apply REVIEWED_GWAY_REMOTE_SHA \
  /absolute/path/to/ocpp-csms /absolute/path/to/ocpp-reports
```

Use the full reviewed GWay Remote commit in place of the placeholder. The
script runs the read-only Ansible preflight, then invokes the canonical
owner installers sequentially with their output attached to the console.
DHCP serving, routed auto-activation and live private diagnostic probing
remain disabled for CSMS. It neither publishes new public services nor
installs AgentOps. It does not declare a transaction across the
three installers: if interrupted, inspect each owner's existing recovery
procedure before repeating. Repeat on the same reviewed pins to reconcile;
installer invocation itself is not a measured changed=0 guarantee.

4. Use Reports' existing satellite configuration and Collector source
   authorization procedure. Obtain the actual approved HTTPS Collector URL
   and distinct source ID/token privately from the operator; use the current
   Reports configuration contract at the pinned revision. Never invent a
   token or reuse a different satellite's token. Do not edit the Collector
   as part of this PR. Re-run Reports' canonical satellite installer once
   the private configuration is ready.

## Field acceptance (separate, on 003 only)

- Verify GWay Remote identity and Watchtower health, without implicit grants.
- Verify route and DNS preference/fallback, Ethernet path to the charger,
  no DHCP server on shared LAN and no interference with unrelated clients.
- Verify CSMS/Discover service active and enabled, data on intended storage,
  and Reports forwarder active with authenticated Collector acknowledgement
  and advancing cursor for the authorized source.
- Review charger evidence before enabling any routed Discover scope or
  persisting redirection. Do not guess charger address, port, protocol or
  identity; use the existing CSMS/Discover field procedure.
- Reboot/power-cycle in a controlled window and verify unattended recovery,
  service health and persisted data/cursors. Record actual evidence and
  repeat deployment on reviewed pins. Do not mark commissioning complete
  from installation output alone.

The full profile catalogue, bootstrap-session binding, cross-component
receipts and physical validation remain follow-up work under #1012/#641.


## Read-provider composition preparation (#1089)

The separate `--apply-read-provider` mode requests the CSMS owner's
`ocpp_csms_mcp_default_read=true` option (requires a reviewed CSMS revision
implementing that option). It leaves an existing saved provider policy
authoritative, and does not register a deployment declaration, change
enrollment or enable wired discovery by itself. Do not use it with the
old component pin until the updated inventory and new versioned managed
recipe have passed CI. Existing issued v1–v4 recipes and their pins are
unchanged. The new default recipe will be activated only after the owner
CSMS change is integrated and exact pins are reviewed. Existing gway-003
requires separate local owner publication and wired configuration.


## Managed bootstrap v5 (#1089)

The `ocpp-satellite` alias now issues v5; previously issued v1–v4 sessions
retain their exact recipes. V5 uses the reviewed immutable GWay Remote
composition commit `0f6da1916e5aada2e43573a13ae8306755e8a99d` with the separate
`satellite-staging-v2.yml` inventory, CSMS `507da1da1601959590bcf02c7437c775617e698d`, and the unchanged Reports pin.
The composition selects the existing `--apply-read-provider` mode, defaults
to the read-only OCPP provider if no saved policy exists, and keeps explicit
operator policy authoritative. No deployment declaration is inferred from
the profile. DHCP, automatic wired discovery and AgentOps stay disabled
in the generic bootstrap; existing 003's wired-auto configuration and
explicit broker declaration require independent owner approval and publication.
Managed fresh enrollment and expiration protection remain identical to v4.
The older credential-only continuation remains unchanged. Do not issue a
new bootstrap URL for already enrolled 003 to perform this update.
