# Appliance NetworkManager uplink policy

The standalone [Ansible playbook](../ansible/playbooks/nm-uplink.yml) is a
local-console provisioning step for a NetworkManager appliance. Appliance
composition in [#1012](https://github.com/arthexis/gway-remote/issues/1012) can
reference it as an approved component. Enrollment and the standard GWAY Remote
install do not run it.

## Ownership and migration inventory

GWay Box's gway-001 manifest inventories local uplink profiles and delegates
NetworkManager helpers to their component sources. The old GWAY monitor's
`projects/monitor/nmcli.py` and Raspberry Pi setup helper are historical code.
GWay AP Kiosk's Ansible installer owns the periodic `gway-uplink-recovery.timer`
and companion service. Its separate `90-arthexis-wifi-role` dispatcher, service
and timer can switch wlan0 between its AP and an explicitly configured fallback
client. Preserve those AP functions. Inventory local dispatcher and systemd
overrides even if the package file list is clean. The source and installed
inventory on the development host showed the AP Kiosk recovery timer enabled
and the Wi-Fi role dispatcher present. That observation does not establish the
installed state of 004.

The recovery timer's health-based route overrides differ from NetworkManager
metric ordering. Where the timer is installed and source ownership is verified,
retire it during separately approved rollout, including an AP Kiosk installer
change or supported opt-out so reinstall does not re-enable it. Record its
prior service and timer state and inspect its owned policy routes before
declaring retirement complete. Keep unrelated dispatchers, services and
routes. The new playbook leaves service state untouched.

Discover owns its proven aliases, scoped redirects and any dedicated charger
DHCP server opt-in. Inventory those settings locally before moving a node to
shared Ethernet. A dedicated-link DHCP server must stay off the shared LAN.
An active IPv4 /32 on eth0 blocks playbook changes that would reactivate
Ethernet because Discover can own such aliases. Review their ownership and
schedule any necessary migration with the Discover operator.
Keep the interface and redirect acceptance with
[ocpp-csms #413](https://github.com/arthexis/ocpp-csms/issues/413) and
[#355](https://github.com/arthexis/ocpp-csms/issues/355). No part of this
playbook changes Discover or the firewall.

## Local recovery and staged configuration

For an unreachable 004, use local HDMI/keyboard or an authorized serial
console. First check carrier, NetworkManager management state, active profile
UUIDs, both route families, saved autoconnect priorities and any dispatcher or
charger DHCP server on eth0. Keep a known working console and establish which
cable leads to a normal DHCP router before trying shared-LAN recovery. Save
the selected profiles privately with original ownership and modes. Include
their backend paths and the active UUIDs in the local recovery notes. Keep
credentials and raw profile output local. If the node already has a working
management uplink, verify it before proceeding.

Create a private local Ansible variable file. Select a new Ethernet UUID
(`uuidgen`) or an existing independent, interface-bound DHCP profile. Keep
the old static profile available for recovery. Resolve any competing
autoconnect priorities before trying the new policy on reboot. Select Wi-Fi
profiles only by reviewed, interface-bound client UUID. Omit wlan0 on AP-only
nodes and omit Wi-Fi on nodes without a selected client. Values below are
examples.

```yaml
nm_uplink:
  ethernet_uuid: "ecaa8ad0-4a17-4576-abde-4a17149dbb48"
  wifi:
    wlan1:
      uuid: "f8cec35d-82d8-4a96-a0ab-9784900585fa"
  # Enable only for a reviewed static charger subnet, using a reserved address
  # outside all DHCP pools and other interface subnets.
  # direct_address: "192.0.2.2/24"
  # direct_uuid: "e1fbed31-0637-4ac9-9e07-33757987010b"
  # Optional source-qualified return-route check for a known routed charger.
  # routed_peer: "203.0.113.10"
  # routed_source: "192.0.2.2"
```

The plan reports how many selected profiles would change. Run it first.

```bash
ansible-playbook -i localhost, ansible/playbooks/nm-uplink.yml -e @uplink.yml
```

For an approved trial, enter the following in one local root Bash console.
NetworkManager's `CheckpointCreate` with no device list covers all current
devices. Flag 2 deletes profiles created during the trial on rollback. Keep
the checkpoint path for explicit rollback or confirmation. The timeout bounds
an interrupted trial. Adjust the 300-second window before creating it if the
checks need more time.

```bash
nm_bus() {
    busctl --system call org.freedesktop.NetworkManager /org/freedesktop/NetworkManager \
        org.freedesktop.NetworkManager "$@"
}
receipt=$(nm_bus CheckpointCreate aouu 0 300 2) &&
    checkpoint=$(printf '%s\n' "$receipt" | cut -d '"' -f2) &&
    test -n "$checkpoint" &&
    ansible-playbook -i localhost, ansible/playbooks/nm-uplink.yml \
        -e @uplink.yml -e nm_uplink_apply=true
```

After a successful trial verify both default routes and DNS, the router's
lease, WireGuard handshake and management reachability, AP access, and the
actual selected OCPP path. With a routed peer, confirm ingress on eth0 and
use `ip route get PEER from LOCAL_ETHERNET_ADDRESS` for egress. Use a
specific Ethernet route from the router's DHCP configuration or reviewed
site routes and rules, including when Wi-Fi carries the better Internet
default. Check both directions with actual packets before accepting the
site. Source selection, policy rules and reverse-path filtering can matter
on a multihomed node. A metric does not isolate traffic.

Keep the configuration with `nm_bus CheckpointDestroy o "$checkpoint"` only
after verification. On failure, run
`nm_bus CheckpointRollback o "$checkpoint"` and verify active UUIDs, profile
contents and reachability. If recovery from a reboot or crash is necessary,
use the console and the private copies to restore only selected preexisting
profiles, delete only UUIDs created by the trial, reload NetworkManager
profiles, then activate the previous UUID on the correct interface. A daemon
checkpoint is runtime state. It cannot serve as a backup across reboot.
Repeat the plan after acceptance and review an approved reboot separately.

## Routing and direct-link behavior

New profiles use DHCP/autoconf and automatic routes and DNS. The default
interface metrics are 50 for wlan1, 100 for a selected wlan0 client, and 200
for eth0, for both IP families. Existing explicit metrics and site route,
DNS and addressing overrides remain in place. Confirm that any such
overrides produce the intended ordering and account for globally configured
NetworkManager settings. When the Wi-Fi default route disappears, Ethernet
can carry ordinary traffic and WireGuard if it has working upstream service.
Metrics alone cannot detect a broken upstream behind an installed default
route.

The optional direct case adds the same reserved secondary IPv4 address to
the DHCP profile and a lower-priority, Ethernet-only static fallback.
NetworkManager probes for duplicates on activation. With the default
12-second IPv4 DHCP timeout and one autoconnect attempt, NetworkManager can
try the fallback when IPv4 is unavailable. Carrier cycling after moving the
cable gives DHCP preference again. If the carrier stays up when the topology
changes, reselect the DHCP profile from the local console. The fallback has
no default route and no IPv6. On a shared LAN use the direct option only
when the address remains reserved and its subnet can coexist with every
uplink. Otherwise omit it and preserve the dedicated topology's profile.
The playbook rejects overlap against current interface prefixes before
adding a direct address and checks active Ethernet prefixes after activation.
Future lease changes and inactive interfaces require site address planning.

Run `bash scripts/test-nm-uplink-isolated.sh` on a development machine with
unprivileged user namespaces, NetworkManager, D-Bus, iproute2, BusyBox udhcpd, and Python websockets.
The lab uses veth for the preferred uplink. Field acceptance requires a
separately authorized 001 simulator to 004 Discover test over an Ethernet
router, with packets and matched OCPP events proving the path.
