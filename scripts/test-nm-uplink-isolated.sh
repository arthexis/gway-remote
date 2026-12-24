#!/usr/bin/env bash
# Debian NetworkManager integration test. All links, daemon state and buses are disposable.
set -euo pipefail
cd "$(dirname "$0")/.."
userns=(-Ur)
if [[ $(id -u) == 0 ]]; then userns=(); fi
exec unshare "${userns[@]}" -nmpf --mount-proc bash -s <<'LAB'
set -euo pipefail
mount --make-rprivate /
mount -t sysfs sysfs /sys
for path in /run /etc/NetworkManager /var/lib/NetworkManager /etc/sysctl.d; do
    mount -t tmpfs tmpfs "$path"
done
mount -t tmpfs tmpfs /var/log
mkdir -p /run/dbus /run/udev/data /etc/NetworkManager/system-connections
export HOME=/run
export DBUS_SYSTEM_BUS_ADDRESS=unix:path=/run/dbus/system_bus_socket
cat >/run/bus.conf <<'XML'
<busconfig>
  <type>system</type>
  <listen>unix:path=/run/dbus/system_bus_socket</listen>
  <policy context="default">
    <allow send_destination="*"/>
    <allow receive_sender="*"/>
    <allow own="*"/>
  </policy>
</busconfig>
XML
dbus-daemon --config-file=/run/bus.conf --fork
trap 'echo "Lab failed on line $LINENO" >&2; nmcli -f DEVICE,STATE,CONNECTION device status >&2 || :; ip -4 route show >&2' ERR
printf '[main]\nplugins=keyfile\ndns=none\nrc-manager=unmanaged\nno-auto-default=*\n'     >/etc/NetworkManager/NetworkManager.conf
wait_netns() {
    for _ in {1..50}; do
        local namespace
        namespace=$(readlink "/proc/$1/ns/net") || return 1
        if [[ "$namespace" != "$(readlink /proc/self/ns/net)" ]]; then return; fi
        sleep .1
    done
    return 1
}
unshare -n -- sleep infinity &
router=$!
unshare -n -- sleep infinity &
charger=$!
wait_netns "$router"
wait_netns "$charger"
ip link add eth0 type veth peer name router0 netns "$router"
ip link add wlan1 type veth peer name preferred-peer netns "$router"
for link in eth0 wlan1; do
    printf 'I:1000\nE:ID_NET_DRIVER=veth\n' >"/run/udev/data/n$(cat /sys/class/net/$link/ifindex)"
done
router_run() { nsenter --target "$router" --net -- "$@"; }
router_run ip link set router0 up
router_run ip link set preferred-peer up
router_run ip addr add 192.0.2.1/24 dev router0
router_run ip addr add 198.51.100.1/24 dev preferred-peer
charger_run() { nsenter --target "$charger" --net -- "$@"; }
router_run ip link add field0 type veth peer name charger0 netns "$charger"
router_run ip addr add 203.0.113.254/24 dev field0
router_run ip link set field0 up
router_run sysctl -qw net.ipv4.ip_forward=1
charger_run ip addr add 203.0.113.1/24 dev charger0
charger_run ip link set charger0 up
charger_run ip route add default via 203.0.113.254
start_nm() {
    NetworkManager --no-daemon >/run/nm.log 2>&1 &
    manager=$!
    for _ in {1..50}; do
        if nmcli -t general status >/dev/null 2>&1; then return; fi
        sleep .1
    done
    return 1
}
bus() {
    busctl call org.freedesktop.NetworkManager /org/freedesktop/NetworkManager         org.freedesktop.NetworkManager "$@"
}
checkpoint() { bus CheckpointCreate aouu 0 90 2 | cut -d '"' -f2; }
primary=ecaa8ad0-4a17-4576-abde-4a17149dbb48
fallback=e1fbed31-0637-4ac9-9e07-33757987010b
config="{\"ethernet_uuid\":\"$primary\",\"direct_uuid\":\"$fallback\",\"direct_address\":\"192.0.2.2/24\"}"
policy() { python3 ansible/roles/nm_uplink/files/nm-uplink.py "$config" "$1"; }
active() { nmcli -g UUID,DEVICE con show --active | grep -Fx "$1:eth0"; }
assert_absent() {
    if grep "$@"; then
        echo 'Unexpected profile or address remained' >&2
        return 1
    fi
}

start_nm
wifi=f8cec35d-82d8-4a96-a0ab-9784900585fa
nmcli con add type wifi ifname wlan1 con-name lab-client ssid lab-client \
    connection.uuid "$wifi" connection.autoconnect no
nmcli con add type wifi ifname wlan0 con-name lab-ap ssid lab-ap \
    connection.autoconnect no 802-11-wireless.mode ap ipv4.method shared
config="${config%\}} ,\"wifi\":{\"wlan1\":{\"uuid\":\"$wifi\"}}}"
plan_or_apply() {
    ANSIBLE_LOCAL_TEMP=/run/ansible-local ANSIBLE_REMOTE_TEMP=/run/ansible-remote \
        ansible-playbook -i localhost, ansible/playbooks/nm-uplink.yml \
        -e "{\"nm_uplink\":$config}" "$@"
}
plan_or_apply --check
# Exercise the real composition entrypoint, selecting only its read-only hook.
provision_plan() {
    ANSIBLE_LOCAL_TEMP=/run/ansible-local ANSIBLE_REMOTE_TEMP=/run/ansible-remote \
        ansible-playbook -i 'gway_remote,' -c local ansible/playbook.yml \
        --tags nm_uplink_preflight -e "{\"nm_uplink\":$config,\"nm_uplink_provision_plan\":true}" "$@"
}
provision_plan --check
nmcli -g UUID con show | assert_absent -Fx "$primary"
if provision_plan -e nm_uplink_action=apply; then
    echo 'Provisioning unexpectedly admitted network activation' >&2
    exit 1
fi
nmcli -g UUID con show | assert_absent -Fx "$primary"
echo 'PASS: appliance preflight plans only and rejects activation'
# A new profile must disappear on rollback, including from the keyfile store.
trial=af477433-1bf2-4f54-9f2f-1d68dc2e112e
cp=$(checkpoint)
nmcli con add type ethernet ifname eth0 con-name trial connection.uuid "$trial" connection.autoconnect no
bus CheckpointRollback o "$cp"
nmcli -g UUID con show | assert_absent -Fx "$trial"
echo "PASS: checkpoint removed a newly persisted profile"
plan_or_apply -e nm_uplink_apply=true
[[ "$(nmcli -g ipv4.route-metric,ipv6.route-metric con show uuid "$wifi")" = $'50\n50' ]]
[[ "$(nmcli -g 802-11-wireless.mode,ipv4.method,ipv4.route-metric con show lab-ap)" = $'ap\nshared\n-1' ]]
echo 'PASS: Ansible set both client metrics and preserved the shared AP profile'
active "$fallback"
ip -4 -o address show eth0 | grep -F '192.0.2.2/24'
ping -I eth0 -c1 -W2 192.0.2.1
policy confirm
policy apply | grep -Fx 'profiles current'
echo 'PASS: direct fallback without DHCP and idempotent repeat'

kill "$manager"
wait "$manager" || :
start_nm
for _ in {1..35}; do
    if active "$fallback"; then break; fi
    sleep 1
done
active "$fallback"
echo 'PASS: fallback autoconnect after NetworkManager restart with persistent keyfiles'

# Separate router namespace supplies DHCP and a more specific route to an
# application endpoint. A second Ethernet veth stands in for the Wi-Fi path.
cat >/run/udhcpd.conf <<'DHCP'
start 192.0.2.100
end 192.0.2.110
interface router0
pidfile /run/udhcpd.pid
lease_file /run/leases
option subnet 255.255.255.0
option router 192.0.2.1
option dns 192.0.2.1
option 0x79 20cb007101c000020100c0000201
DHCP
touch /run/leases
nsenter --target "$router" --net -- busybox udhcpd -f -I 192.0.2.1 -a 500 \
    /run/udhcpd.conf >/run/udhcpd.log 2>&1 &
dhcp=$!
for _ in {1..30}; do
    if [[ -s /run/udhcpd.pid ]]; then break; fi
    kill -0 "$dhcp" || { cat /run/udhcpd.log >&2; exit 1; }
    sleep .1
done
router_run ip link set router0 down
sleep 8
router_run ip link set router0 up
for _ in {1..40}; do
    if active "$primary" && ip -4 route show default dev eth0 | grep -q .; then break; fi
    sleep 1
done
active "$primary"
ip -4 route show default dev eth0 | grep -F 'via 192.0.2.1'
nmcli -g IP4.DNS device show eth0 | grep -Fx "192.0.2.1"
echo 'PASS: after carrier loss the DHCP profile reclaimed Ethernet from static fallback'
nmcli con add type ethernet ifname wlan1 con-name preferred     ipv4.method manual ipv4.addresses 198.51.100.2/24 ipv4.gateway 198.51.100.1     ipv4.route-metric 50 ipv6.method disabled
nmcli con up preferred
# The DHCP profile can also retain the configured direct address.
# Select the DHCP route's actual source, not the static address or an
# unordered list of all addresses. Keep the direct profile contract.
eth_lease=$(ip -4 route show default dev eth0 proto dhcp | awk '{for(i=1;i<NF;i++) if($i=="src") print $(i+1)}')
[[ "$eth_lease" =~ ^192[.]0[.]2[.]10[0-9]$|^192[.]0[.]2[.]110$ ]]
ip -4 -o addr show dev eth0 | grep -F " $eth_lease/24 "
[[ "$(nmcli -g ipv4.addresses con show uuid "$primary")" = '192.0.2.2/24' ]]
for _ in {1..20}; do
    if ip -4 route get 203.0.113.2 | grep -qF 'dev wlan1' &&
       ip -4 route get 203.0.113.1 from "$eth_lease" | grep -qF 'dev eth0'; then
        break
    fi
    sleep .2
done
ip -4 route show default | grep -E 'dev eth0.*metric 200'
ip -4 route get 203.0.113.2 | grep -F 'dev wlan1'
ip -4 route get 203.0.113.1 from "$eth_lease" | grep -F 'dev eth0'
ping -I "$eth_lease" -c1 -W2 203.0.113.1
ocpp_exchange() {
    rm -f /run/ocpp-ready
    OCPP_ADDRESS="$1" python3 - <<'PYTEST' &
import asyncio
import json
import os
from pathlib import Path

import websockets


async def main():
    complete = asyncio.get_running_loop().create_future()

    async def handle(socket):
        try:
            assert socket.remote_address[0] == "203.0.113.1"
            assert socket.subprotocol == "ocpp1.6"
            request = json.loads(await asyncio.wait_for(socket.recv(), timeout=2))
            assert request[:3] == [2, "lab-boot", "BootNotification"], request
            await socket.send(json.dumps([3, "lab-boot", {
                "status": "Accepted",
                "currentTime": "2026-01-01T00:00:00Z",
                "interval": 60,
            }]))
            complete.set_result(None)
        except Exception as exc:
            complete.set_exception(exc)

    async with websockets.serve(handle, os.environ["OCPP_ADDRESS"], 8000, subprotocols=["ocpp1.6"]):
        Path("/run/ocpp-ready").touch()
        await asyncio.wait_for(complete, timeout=6)


asyncio.run(main())
PYTEST
    listener=$!
    for _ in {1..30}; do
        [[ -f /run/ocpp-ready ]] && break
        sleep .1
    done
    charger_run env OCPP_ADDRESS="$1" python3 - <<'PYTEST'
import asyncio
import json
import os

import websockets


async def main():
    async with websockets.connect(
        f'ws://{os.environ["OCPP_ADDRESS"]}:8000/lab', subprotocols=["ocpp1.6"], open_timeout=2,
    ) as socket:
        await socket.send(json.dumps([2, "lab-boot", "BootNotification", {
            "chargePointVendor": "Lab",
            "chargePointModel": "Isolated",
        }]))
        response = json.loads(await asyncio.wait_for(socket.recv(), timeout=2))
        assert response[:2] == [3, "lab-boot"], response
        assert response[2]["status"] == "Accepted", response


asyncio.run(main())
PYTEST
    wait "$listener"
}
ocpp_exchange "$eth_lease"
nmcli con down preferred
ip -4 route get 203.0.113.2 | grep -F 'dev eth0'
echo 'PASS: DHCP default, preferred uplink, routed OCPP BootNotification on eth0 and link-loss fallback'

if command -v wg >/dev/null && ip link add wg-trial type wireguard; then
    umask 077
    wg genkey >/run/satellite.key
    wg genkey >/run/charger.key
    satellite_public=$(wg pubkey </run/satellite.key)
    charger_public=$(wg pubkey </run/charger.key)
    charger_run ip addr add 203.0.113.2/24 dev charger0
    charger_run ip link add wg-trial type wireguard
    charger_run wg set wg-trial listen-port 51820 private-key /run/charger.key \
        peer "$satellite_public" allowed-ips 10.77.0.2/32
    charger_run ip address add 10.77.0.1/30 dev wg-trial
    charger_run ip link set wg-trial up
    wg set wg-trial private-key /run/satellite.key peer "$charger_public" \
        allowed-ips 10.77.0.1/32 endpoint 203.0.113.2:51820
    ip address add 10.77.0.2/30 dev wg-trial
    ip link set wg-trial up
    ping -c2 -W2 10.77.0.1
    wg show wg-trial latest-handshakes | awk '$2 > 0 { ok=1 } END { exit !ok }'
    ip link delete wg-trial
    charger_run ip link delete wg-trial
    umask 022
    echo 'PASS: WireGuard exchanged traffic via the Ethernet default'
else
    echo 'WireGuard is required for the isolated acceptance lab' >&2
    exit 1
fi

# An overlapping live subnet must block the candidate and rollback must
# restore both the previous active profile and its persistent settings.
nmcli con modify preferred ipv4.addresses 192.0.2.250/24 ipv4.gateway ''
nmcli con up preferred
old_metric=$(nmcli -g ipv4.route-metric con show uuid "$primary")
cp=$(checkpoint)
nmcli con modify uuid "$primary" ipv4.route-metric 299
if policy plan; then
    echo 'Overlapping candidate unexpectedly accepted' >&2
    exit 1
fi
bus CheckpointRollback o "$cp"
[[ "$(nmcli -g ipv4.route-metric con show uuid "$primary")" = "$old_metric" ]]
active "$primary"
nmcli con down preferred
echo 'PASS: overlap rejected and checkpoint restored the profile'

# With the lease gone and the secondary address claimed by the router, both
# activation attempts must fail, leaving the address off the satellite.
kill "$dhcp"
wait "$dhcp" || :
nmcli con down uuid "$primary"
router_run ip addr add 192.0.2.2/24 dev router0
if nmcli -w 20 con up uuid "$fallback"; then
    echo 'Static activation unexpectedly accepted a duplicate address' >&2
    exit 1
fi
ip -4 -o addr show eth0 | assert_absent -F '192.0.2.2/24'
echo 'PASS: duplicate static address rejected'

router_run ip addr del 192.0.2.2/24 dev router0
router_run ip addr add 192.0.2.105/24 dev router0
sed -i -e 's/^start .*/start 192.0.2.105/' -e 's/^end .*/end 192.0.2.105/' /run/udhcpd.conf
: >/run/leases
rm -f /run/udhcpd.pid
nsenter --target "$router" --net -- busybox udhcpd -f -I 192.0.2.1 -a 0 \
    /run/udhcpd.conf >/run/udhcpd-conflict.log 2>&1 &
conflict_dhcp=$!
for _ in {1..30}; do
    [[ -s /run/udhcpd.pid ]] && break
    sleep .1
done
if nmcli -w 20 con up uuid "$primary"; then
    echo 'DHCP activation unexpectedly accepted a conflicting lease' >&2
    exit 1
fi
grep -Ei 'ACK.*192[.]0[.]2[.]105' /run/udhcpd-conflict.log
ip -4 -o addr show eth0 | assert_absent -F '192.0.2.105/'
echo 'PASS: duplicate DHCP lease rejected'
# Build a real shared Ethernet segment. The second veth is the preferred
# NIC model. The stored Wi-Fi client and AP remain separately tested above.
kill "$conflict_dhcp"
wait "$conflict_dhcp" || :
router_run ip addr flush dev router0
router_run ip addr flush dev preferred-peer
router_run ip link add lan type bridge
router_run ip link set router0 master lan
router_run ip link set preferred-peer master lan
router_run ip addr add 192.0.2.1/24 dev lan
router_run ip link set lan up
rm -f /run/udhcpd.pid
: >/run/leases
sed -i 's/^interface router0/interface lan/' /run/udhcpd.conf
router_run busybox udhcpd -f -I 192.0.2.1 -a 500 /run/udhcpd.conf >/run/udhcpd-shared.log 2>&1 &
for _ in {1..30}; do
    [[ -s /run/udhcpd.pid ]] && break
    sleep .1
done
nmcli con modify preferred ipv4.addresses 192.0.2.250/24 ipv4.gateway 192.0.2.1
nmcli con up preferred
nmcli con modify uuid "$primary" ipv4.addresses '' ipv4.never-default yes \
    ipv4.ignore-auto-routes yes ipv4.ignore-auto-dns yes connection.autoconnect-priority 5
nmcli con modify uuid "$fallback" connection.autoconnect-priority 99
nmcli con up uuid "$fallback"
config="{\"ethernet_uuid\":\"$primary\",\"legacy_static_uuid\":\"$fallback\",
  \"restore_auto_routes\":true,\"wifi\":{\"wlan1\":{\"uuid\":\"$wifi\"}},
  \"same_lan\":{\"wifi_interface\":\"wlan1\",\"ethernet_lease\":\"192.0.2.105/24\",
                 \"gateway\":\"192.0.2.1\",\"table\":1100,\"priority\":1100}}"
policy apply
# Test the resulting routing under strict filtering. NetworkManager can
# select its own rp_filter value during a connection activation.
sysctl -qw net.ipv4.conf.eth0.rp_filter=1 net.ipv4.conf.wlan1.rp_filter=1
active "$primary"
[[ "$(nmcli -g ipv4.never-default,ipv4.ignore-auto-routes,ipv4.ignore-auto-dns con show uuid "$primary")" = $'no\nno\nno' ]]
[[ "$(nmcli -g connection.autoconnect,connection.autoconnect-priority con show uuid "$fallback")" = $'no\n99' ]]
ip -4 route show default | grep -E 'dev eth0.*metric 200'
ip -4 route get 203.0.113.2 | grep -E 'dev wlan1.*src 192.0.2.250'
ip -4 route get 203.0.113.1 from 192.0.2.105 | grep -E 'dev eth0 table 1100'
ip -4 route get 192.0.2.1 from 192.0.2.105 | grep -E 'dev eth0 table 1100'
ping -I 192.0.2.105 -c2 -W2 203.0.113.1
router_run ip neigh flush dev lan
router_run ping -c2 -W2 192.0.2.105
router_run ping -c2 -W2 192.0.2.250
router_run ip neigh show to 192.0.2.105 dev lan | grep -F "lladdr $(cat /sys/class/net/eth0/address)"
router_run ip neigh show to 192.0.2.250 dev lan | grep -F "lladdr $(cat /sys/class/net/wlan1/address)"
for link in eth0 wlan1; do
    [[ "$(cat /proc/sys/net/ipv4/conf/"$link"/arp_ignore)" = 1 ]]
    [[ "$(cat /proc/sys/net/ipv4/conf/"$link"/arp_announce)" = 2 ]]
    [[ "$(cat /proc/sys/net/ipv4/conf/"$link"/rp_filter)" = 1 ]]
done
ocpp_exchange 192.0.2.105
echo 'PASS: shared LAN kept both defaults, Ethernet source/return path, per-interface ARP and routed OCPP'
policy confirm
policy apply | grep -Fx 'profiles current'

# Stage a real persistent edit, then discard NetworkManager's in-memory
# checkpoint by restarting NM before explicit recovery.
config="${config%\}},\"ethernet_metric\":222}"
nmcli con modify uuid "$primary" ipv4.route-metric -1 ipv6.route-metric -1
policy apply
kill "$manager"
wait "$manager" || :
start_nm
if policy confirm; then
    echo 'Confirmation accepted a lost runtime checkpoint' >&2
    exit 1
fi
policy rollback
[[ "$(nmcli -g ipv4.route-metric,ipv6.route-metric con show uuid "$primary")" = $'-1\n-1' ]]
test ! -e /var/lib/NetworkManager/gway-uplink-trial/pending.json
echo 'PASS: persistent rollback restored saved settings after NetworkManager restart'
LAB
