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

## On the new node only

1. Verify hostname, ARM64 OS, microSD persistence, power, and network connectivity.
   Review existing Ethernet DHCP profile and authorized Wi-Fi client profiles.
   Use the private UUID selection described in [uplink policy](nm-uplink-policy.md).
   Plan first; use the separate approved console trial, then confirm or roll
   back. No automatic network activation is performed by this profile.
2. Use the [existing bootstrap command](operator-commands.md) on Watchtower:
   `sudo gway-remote register gway-003`. Confirm whether any former registration
   exists before issuance; do not use replacement/repair implicitly. Execute
   the privately delivered command only on 003. Verify enrollment, host key,
   tunnel and runtime separately. Do not grant execution or managed repository
   writes as a consequence of this profile.
3. On the new node, as the intended non-root operator, obtain clean local
   checkouts of GWay Remote and the two pinned owner revisions listed in the
   staging inventory. Review pins before applying. Make the Ansible source
   revision the reviewed commit containing this profile. Create a private
   variables file outside all repositories with the absolute checkout paths,
   `satellite_csms_checkout`, `satellite_reports_checkout`, and
   `satellite_remote_revision` (full reviewed GWay Remote commit).
   Do not include passwords or tokens. Then run only after explicit operator
   approval, while the charger is disconnected:

```sh
ansible-playbook -i ansible/inventory/satellite-staging.yml \
  ansible/playbooks/provision-satellite.yml --limit gway-003 \
  -e @/absolute/private/satellite-vars.yml \
  -e '{"satellite_action":"apply","satellite_console_approved":true}'
```

The playbook calls each existing canonical owner installer, in order, with
clean exact revisions and with DHCP serving, routed auto-activation and live
private diagnostic probing disabled for CSMS. It neither publishes public
services nor installs AgentOps. It does not declare a transaction across the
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
