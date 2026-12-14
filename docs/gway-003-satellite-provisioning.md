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

## Primary installation path: profiled bootstrap URL

After the integration has passed CI, been reviewed and installed on Watchtower
through its existing release process, use the privileged **local** Watchtower
console to review registration history, then issue:

```sh
sudo gway-remote register status
sudo gway-remote register gway-003 --profile ocpp-satellite --minutes 60
```

Run the printed one-time command directly on the 003 console as the intended
non-root operator. Keep the URL private. The profile version is
`ocpp-satellite-v2`, restricted to fresh gway-003 enrollment. It pins the
corrected installer composition at `1827316cf9879a0344ecb18ed0425ae630aae4e4`
and the original two owner source revisions. Previously issued v1 sessions
retain the original recipe and must not be relabeled or reused for v2.
It installs prerequisites, enrolls the tunnel and prepares the executor using
the existing bootstrap, then fetches the pinned sources and runs the
existing Ansible composition as the selected non-root operator. One preflight
task validates each exact revision and clean Git working tree before any
owner installer runs; successful output reports only the component name. A normal
local sudo password prompt is permitted; no sudoers policy is weakened.
The URL is acknowledged only after local profile installation returns success.
The acknowledgement is a client report, not independent operational evidence.

Do not use repair or replacement URLs to select a profile. If installation
fails after enrollment, preserve the tunnel and inspect the exact failure.
For the failed v1 installation on 003, do not reuse the exposed old URL.
Use the console-only recovery below; do not replace the peer or issue a second
enrollment. The bootstrap does not activate NetworkManager changes,
grant execution or repository deployment authority, configure Collector
credentials, prove replication, or certify physical reboot recovery.

## Recover an already enrolled 003 (failed v1 installation)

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
git -C "$work" fetch --no-tags --depth=1 origin 288772b7bc5b9258070ada990060d2d7143774b1
git -C "$work" checkout --detach FETCH_HEAD
test "$(git -C "$work" rev-parse HEAD)" = 288772b7bc5b9258070ada990060d2d7143774b1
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
