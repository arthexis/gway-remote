# Appliance NetworkManager uplink policy

Use the [NetworkManager role](../ansible/roles/nm_uplink/tasks/main.yml) through
the [local-console playbook](../ansible/playbooks/nm-uplink.yml). The role is an
explicit component for the appliance composition work in
[#1012](https://github.com/arthexis/gway-remote/issues/1012). It defaults to
planning, including in Ansible check mode. Ordinary GWAY Remote provisioning
and enrollment do not invoke it by default. A reviewed provisioning inventory
can select `nm_uplink_provision_plan: true` and supply the explicit `nm_uplink`
configuration; the canonical `ansible/playbook.yml` runs a read-only preflight
before its ordinary installation roles. Use `--tags nm_uplink_preflight` to
select only that hook. It rejects apply/confirm/rollback requests; actual
profile trials remain on the separate console playbook. This is an explicit
composition hook, not the completed versioned profile framework in #1012.
Choosing this component issues no deployment or provider grant.

## Ownership and rollout review

- GWay Box's gway-001 manifest inventories uplink profiles and delegates
  NetworkManager helpers to component sources. The old GWAY monitor's
  `projects/monitor/nmcli.py` and Raspberry Pi setup helper are historical.
- GWay AP Kiosk owns `gway-uplink-recovery.timer` and its companion service.
  At AP Kiosk revision `e951b1e`, its installer enables the timer and its helper
  can install a temporary IPv4 default with metric 5 and protocol 242. A rollout opt-out needs review in AP
  Kiosk. Have its installer preserve the existing default and honor a
  site-selected opt-out on both fresh installs and reinstall. Before any
  authorized retirement, record enablement, activity, installed unit
  ownership, helper state and both default routes. Stop the timer, let any
  running recovery invocation finish, and inspect `ip -4 route show default proto 242`.
  If ownership and the exact gateway and interface match the helper's last
  override, remove that one route with
  `ip -4 route del default via GATEWAY dev INTERFACE metric 5 proto 242`.
  Verify that NetworkManager still supplies both intended defaults. Restore
  the previous enablement and activity on rollback. This repository changes
  neither unit. The separate `90-arthexis-wifi-role` dispatcher and its units
  manage wlan0 AP/client policy and stay installed.
- Discover owns proven aliases, redirects and any dedicated-link DHCP server.
  Keep DHCP server opt-ins on their dedicated links. Before connecting 004
  to shared Ethernet, verify locally that eth0 cannot serve DHCP there.
  An active eth0 IPv4 /32 blocks Ethernet reactivation pending ownership
  review. Preserve Discover settings and firewall policy. Coordinate packet
  acceptance with [#415](https://github.com/arthexis/ocpp-csms/issues/415),
  [PR #416](https://github.com/arthexis/ocpp-csms/pull/416),
  [#413](https://github.com/arthexis/ocpp-csms/issues/413) and
  [#355](https://github.com/arthexis/ocpp-csms/issues/355).

## Local recovery and staged migration

For 004, use a local HDMI keyboard or authorized serial console. Identify the
DHCP LAN cable, inspect carrier, NetworkManager management state, active
profile UUIDs, both route families and VLAN or policy rules. Inventory
dispatchers and service ownership. Keep the known working console. Save
private copies of selected keyfiles and record their original activation
state, ownership and modes. Do not attach the LAN cable until the
dedicated-link DHCP server check is complete. Keep private profile output
and credentials on the console.

Use a private Ansible variable file and select interface-bound profiles by
UUID. Select an existing DHCP Ethernet profile or assign a new UUID with
`uuidgen`. Name any active static Ethernet profile in `legacy_static_uuid`
only after verifying it is the superseded one. The migration disables its
autoconnect while retaining its addresses, priority and ability to activate
manually. With `restore_auto_routes: true`, the selected DHCP profile
accepts automatic routes and DNS and can supply a default in both families,
and gets autoconnect priority 20. Omit the option where a restrictive setting
is intentional. Review competing profile priorities separately. Select only
reviewed Wi-Fi clients and omit wlan0 on AP-only nodes.

```yaml
nm_uplink:
  ethernet_uuid: "ecaa8ad0-4a17-4576-abde-4a17149dbb48"
  # Enable only for the reviewed managed legacy migration.
  # legacy_static_uuid: "e662044d-0b8d-423e-9f7a-e4b644b840de"
  # restore_auto_routes: true
  wifi:
    wlan1:
      uuid: "f8cec35d-82d8-4a96-a0ab-9784900585fa"
  # Optional direct charger link, using an address reserved outside every
  # DHCP pool and on a different subnet from other local interfaces.
  # direct_address: "198.51.100.2/24"
  # direct_uuid: "e1fbed31-0637-4ac9-9e07-33757987010b"
  # Optional shared IPv4 LAN. Reserve the Ethernet lease at the router.
  # same_lan:
  #   wifi_interface: wlan1
  #   ethernet_lease: "192.0.2.100/24"
  #   gateway: "192.0.2.1"
  #   table: 1100
  #   priority: 1100
  # Optional source-qualified OCPP path check.
  # routed_peer: "203.0.113.10"
  # routed_source: "192.0.2.100"
```

Run the plan first. Only an approved console trial should run the apply
command from a root shell. Pause concurrent administration during the trial.

```bash
ansible-playbook -i localhost, ansible/playbooks/nm-uplink.yml -e @uplink.yml
ansible-playbook -i localhost, ansible/playbooks/nm-uplink.yml -e @uplink.yml \
    -e nm_uplink_action=apply
```

Apply stages persistent profiles under a 300-second checkpoint scoped to the
present devices being changed. It records the selected preexisting keyfiles,
new UUIDs and affected sysctls in a private durable journal before writing.
A failure attempts rollback. A pending trial blocks subsequent applies.
The NetworkManager timeout handles runtime rollback if the console drops.
After timeout, a process interruption or a system restart, use the rollback
command to reconcile the disk journal. If the runtime checkpoint is already
gone, activate the recorded previous profile UUIDs on their original links
after restoring the keyfiles. Verify management reachability from the
console before leaving the node. If NetworkManager cannot start, use the
private copies collected before the trial and recover the daemon locally
before reconciling the journal. Treat the journal like a credential store.

Before confirming, verify DHCP lease and DNS, both defaults, Ethernet
fallback after real carrier loss, AP access, WireGuard handshake and
management reachability. With an OCPP peer, check ingress on eth0 and
`ip route get PEER from ETHERNET_ADDRESS` for return traffic. Check packets
in both directions. Confirm within the checkpoint window after checks pass,
or roll back. Then repeat the plan and schedule any approved reboot
verification separately.

```bash
ansible-playbook -i localhost, ansible/playbooks/nm-uplink.yml -e nm_uplink_action=confirm
# To reject or recover a pending trial:
ansible-playbook -i localhost, ansible/playbooks/nm-uplink.yml -e nm_uplink_action=rollback
```

## Routing behavior

IPv4 and IPv6 client route metrics default to 50 for wlan1, 100 for optional
client wlan0 and 200 for eth0. Explicit profile metrics and site overrides
remain in place. Metrics choose among installed routes. Ethernet can carry
ordinary traffic and WireGuard when the preferred default disappears.
A Wi-Fi default can stay installed while the upstream is broken.

The shared-LAN option uses two distinct IPv4 addresses on the same subnet
and requires a dedicated wlan1 client.
Reserve the Ethernet address in DHCP, and reserve the selected route table
and rule priority for this role. The main table retains both default routes.
An Ethernet-source rule uses a connected route and the reviewed gateway in
its own table. Per-interface ARP settings limit replies to the address-owning link. The
role leaves reverse-path filtering to NetworkManager and site policy.
Review site sysctl overrides and additional policy rules. The shared-LAN option
rejects collisions, overlap on unrelated interfaces and existing competing
route settings. The reservation and gateway must remain stable after
confirmation. An IPv6 same-prefix source-routing policy and IPv6 RA
failover need separate validation. Metrics and source rules do not isolate
OCPP traffic. Discover owns its interface binding and ingress checks.

For a direct link, NetworkManager probes the explicitly reserved secondary
address for duplicates. If DHCP does not yield usable IPv4 within the
bounded activation window, the lower-priority static fallback has the
secondary address and no default. NetworkManager retries DHCP after a
carrier-down interval long enough to deactivate the fallback. If carrier
stays up, use the console to select the DHCP UUID after verifying the
topology. Avoid a secondary subnet overlapping another interface, including
inactive site profiles that the current overlap check cannot see.

The [isolated lab](../scripts/test-nm-uplink-isolated.sh) uses real
NetworkManager, BusyBox DHCP, a shared bridge, separate router and peer
namespaces, WireGuard and a fixture that exchanges OCPP 1.6 messages. A
veth models the preferred Wi-Fi link. NetworkManager restart exercises
persistent configuration and interruption recovery. A host reboot, radio
behavior, IPv6 RA and 001 simulator → router → 004 Discover each require
separate evidence. Physical validation waits for explicit authorization
and verified reachability.
