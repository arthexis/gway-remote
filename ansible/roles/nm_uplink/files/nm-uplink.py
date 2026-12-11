"""Plan and converge explicitly selected NetworkManager uplink profiles."""

import base64
import fcntl
import ipaddress
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import uuid


def run(*args):
    result = subprocess.run(args, text=True, capture_output=True, timeout=45)
    if result.returncode:
        # nmcli errors can include connection names and other local details.
        raise ValueError(f"{args[0]} operation failed (exit {result.returncode})")
    return result.stdout.strip()


def nm(*args):
    return run("nmcli", "--wait", "35", *args)


def get(profile, key):
    return nm("-g", key, "--escape", "no", "connection", "show", "uuid", profile)


def assignments(values):
    return [item for pair in values.items() for item in pair]


def profile_uuid(value):
    if not isinstance(value, str) or str(uuid.UUID(value)) != value:
        raise ValueError("Select profiles by canonical UUID")
    return value


def metric(value):
    if type(value) is not int or not 1 <= value <= 4294967295:
        raise ValueError("Route metrics must be positive integers")
    return str(value)


def addresses():
    return {
        link["ifname"]: [
            ipaddress.ip_interface(f'{addr["local"]}/{addr["prefixlen"]}')
            for addr in link.get("addr_info", [])
            if addr["scope"] == "global"
        ]
        for link in json.loads(run("ip", "-j", "address", "show"))
    }


def check_overlap(ethernet, links, shared=None):
    for link, others in links.items():
        if link == "eth0":
            continue
        for addr in ethernet:
            for other in others:
                if addr.ip == other.ip:
                    raise ValueError(f"Ethernet address duplicates an address on {link}")
                if addr.version != other.version or not addr.network.overlaps(other.network):
                    continue
                if shared and link == shared[0] and addr.network == other.network == shared[1].network:
                    continue
                raise ValueError(f"Ethernet address prefix overlaps {link}")


def same_lan(config):
    spec = config.get("same_lan")
    if spec is None:
        return None
    if set(spec) != {"wifi_interface", "ethernet_lease", "gateway", "table", "priority"}:
        raise ValueError("Provide the selected Wi-Fi interface, reserved Ethernet lease, gateway, table and priority")
    wifi = spec["wifi_interface"]
    if wifi != "wlan1" or wifi not in config.get("wifi", {}):
        raise ValueError("Same-LAN routing requires a selected dedicated wlan1 client")
    lease = ipaddress.IPv4Interface(spec["ethernet_lease"])
    gateway = ipaddress.IPv4Address(spec["gateway"])
    if (lease.network.prefixlen < 1 or gateway not in lease.network
            or gateway == lease.ip or lease.ip in (lease.network.network_address, lease.network.broadcast_address)
            or gateway in (lease.network.network_address, lease.network.broadcast_address)):
        raise ValueError("Expected a reserved Ethernet lease and gateway on the same IPv4 LAN")
    table, priority = spec["table"], spec["priority"]
    if (type(table) is not int or type(priority) is not int
            or not 1000 <= table <= 32765 or not 1000 <= priority <= 32765):
        raise ValueError("Select unused route table and rule priority numbers from 1000 to 32765")
    return wifi, lease, gateway, table, priority


def shared_settings(profile, existing, shared):
    _, lease, gateway, table, priority = shared
    rule = f"priority {priority} from {lease.ip} table {table}"
    routes = [
        f"{lease.network} 0 table={table}",
        f"0.0.0.0/0 {gateway} 0 table={table} onlink=true",
    ]
    current_rule = get(profile, "ipv4.routing-rules") if existing else ""
    current_routes = get(profile, "ipv4.routes") if existing else ""
    if current_rule.replace("/32", "") not in ("", rule):
        raise ValueError("Selected Ethernet profile already has explicit IPv4 routing rules")
    # The terse nmcli output can reorder route entries and attributes.
    expected_routes = {frozenset(route.split()) for route in routes}
    saved_routes = {frozenset(route.split()) for route in current_routes.split(",")}
    if current_routes and saved_routes != expected_routes:
        raise ValueError("Selected Ethernet profile already has explicit IPv4 routes")
    settings = {}
    if not current_routes:
        settings["ipv4.routes"] = ", ".join(routes)
    if not current_rule:
        settings["ipv4.routing-rules"] = rule
    return settings


def plan(config):
    allowed = {
        "ethernet_uuid", "wifi", "ethernet_metric", "direct_address", "direct_uuid",
        "routed_peer", "routed_source", "same_lan", "legacy_static_uuid", "restore_auto_routes",
    }
    if config.keys() - allowed:
        raise ValueError("Unknown uplink configuration field")
    route = routed_probe(config)
    shared = same_lan(config)
    ethernet = profile_uuid(config["ethernet_uuid"])
    direct = config.get("direct_address")
    fallback = config.get("direct_uuid")
    if bool(direct) != bool(fallback):
        raise ValueError("Direct address and fallback UUID must be specified together")
    if direct:
        direct = ipaddress.IPv4Interface(direct)
        if (direct.ip.is_multicast or direct.ip.is_unspecified or direct.ip.is_loopback
                or direct.network.prefixlen == 0
                or (direct.network.prefixlen < 31 and
                    direct.ip in (direct.network.network_address, direct.network.broadcast_address))):
            raise ValueError("Direct address must be a usable unicast IPv4 address")
        fallback = profile_uuid(fallback)
        if fallback == ethernet:
            raise ValueError("Ethernet profiles must use distinct UUIDs")
        check_overlap([direct], addresses())

    existing = set(nm("-g", "UUID", "connection", "show").splitlines())
    eth_metric = metric(config.get("ethernet_metric", 200))
    desired = {
        "connection.autoconnect": "yes",
        "ipv4.method": "auto",
        "ipv4.dhcp-timeout": "12",
        "ipv4.dad-timeout": "2000",
        "ipv6.dhcp-timeout": "12",
    }
    if direct:
        desired.update({
            "ipv4.addresses": str(direct),
            "ipv4.may-fail": "no",
            "connection.autoconnect-priority": "20",
            "connection.autoconnect-retries": "1",
        })
    if config.get("restore_auto_routes", False) is True:
        for family in ("ipv4", "ipv6"):
            for key in ("never-default", "ignore-auto-routes", "ignore-auto-dns"):
                desired[f"{family}.{key}"] = "no"
        desired.setdefault("connection.autoconnect-priority", "20")
    elif config.get("restore_auto_routes", False) is not False:
        raise ValueError("restore_auto_routes must be a boolean")
    if shared:
        if ethernet in existing and get(ethernet, "ipv4.route-table") not in ("0", "254"):
            raise ValueError("Same-LAN routing requires DHCP routes in the main table")
        desired.update(shared_settings(ethernet, ethernet in existing, shared))
    changes = []
    if ethernet in existing:
        validate_profile(ethernet, "eth0", "802-3-ethernet")
        if get(ethernet, "ipv4.method") != "auto":
            raise ValueError("Select a DHCP Ethernet profile or a new UUID; preserve static profiles")
        if direct:
            current = get(ethernet, "ipv4.addresses")
            if current and current != str(direct):
                raise ValueError("Selected Ethernet profile already owns other addresses")
            if get(ethernet, "ipv4.gateway"):
                raise ValueError("Use a separate DHCP profile for the direct fallback policy")
        # Preserve explicit route, DNS, timeout and IPv6 method overrides.
        defaults = {"ipv4.dhcp-timeout": "0", "ipv6.dhcp-timeout": "0", "ipv4.dad-timeout": "-1"}
        for key, value in defaults.items():
            if get(ethernet, key) != value:
                if key == "ipv4.dad-timeout" and direct and int(get(ethernet, key)) <= 0:
                    raise ValueError("Direct address requires enabled IPv4 duplicate detection")
                if direct and key == "ipv4.dhcp-timeout" and not 1 <= int(get(ethernet, key)) <= 30:
                    raise ValueError("Direct fallback requires a bounded IPv4 DHCP timeout")
                desired.pop(key)
    else:
        desired["ipv6.method"] = "auto"
        desired.setdefault("connection.autoconnect-priority", "20")
        for family in ("ipv4", "ipv6"):
            for key in ("never-default", "ignore-auto-routes", "ignore-auto-dns"):
                desired[f"{family}.{key}"] = "no"

    for family in ("ipv4", "ipv6"):
        key = family + ".route-metric"
        if ethernet not in existing or get(ethernet, key) == "-1":
            desired[key] = eth_metric
    changes.append((ethernet, "eth0", desired, ethernet not in existing))

    if fallback:
        fallback_settings = {
            "connection.autoconnect": "yes",
            "connection.autoconnect-priority": "10",
            "ipv4.method": "manual",
            "ipv4.addresses": str(direct),
            "ipv4.may-fail": "no",
            "ipv4.never-default": "yes",
            "ipv4.dad-timeout": "2000",
            "ipv4.route-metric": eth_metric,
            "ipv6.method": "disabled",
        }
        if fallback in existing:
            validate_profile(fallback, "eth0", "802-3-ethernet")
            if (get(fallback, "connection.id") != f"GWAY eth0 {fallback}"
                    or get(fallback, "ipv4.addresses") != str(direct)
                    or get(fallback, "ipv4.gateway")):
                raise ValueError("Select a new fallback UUID or the existing matching GWAY profile")
        changes.append((fallback, "eth0", fallback_settings, fallback not in existing))

    selected = {ethernet, fallback}
    legacy = config.get("legacy_static_uuid")
    if legacy is not None:
        legacy = profile_uuid(legacy)
        if legacy in selected:
            raise ValueError("Legacy and replacement profile UUIDs must be distinct")
        validate_profile(legacy, "eth0", "802-3-ethernet")
        if get(legacy, "ipv4.method") != "manual":
            raise ValueError("Select only a reviewed static-only legacy Ethernet profile")
        changes.append((legacy, "eth0", {"connection.autoconnect": "no"}, False))
        selected.add(legacy)
    for interface, spec in config.get("wifi", {}).items():
        if interface not in {"wlan0", "wlan1"} or spec.keys() - {"uuid", "metric"}:
            raise ValueError("Select only wlan0 or wlan1 Wi-Fi client profiles")
        profile = profile_uuid(spec["uuid"])
        if profile in selected:
            raise ValueError("Profile UUIDs must be distinct")
        selected.add(profile)
        validate_profile(profile, interface, "802-11-wireless")
        if get(profile, "802-11-wireless.mode") not in ("", "infrastructure"):
            raise ValueError("Selected Wi-Fi profile is not a client")
        settings = {}
        for family in ("ipv4", "ipv6"):
            if get(profile, f"{family}.method") == "shared":
                raise ValueError("Shared Wi-Fi profiles cannot be selected")
            key = family + ".route-metric"
            if get(profile, key) == "-1":
                settings[key] = metric(spec.get("metric", 50 if interface == "wlan1" else 100))
        changes.append((profile, interface, settings, False))

    changes = [
        (profile, interface, {key: value for key, value in settings.items()
                              if create or get(profile, key) != value}, create)
        for profile, interface, settings, create in changes
    ]
    links = addresses()
    check_overlap(links.get("eth0", []), links, shared)
    return changes, route


def routed_probe(config):
    peer, source = config.get("routed_peer"), config.get("routed_source")
    if peer is None and source is None:
        return None
    peer = ipaddress.ip_address(peer)
    source = ipaddress.ip_address(source)
    if peer.version != source.version or peer == source:
        raise ValueError("Routed peer and Ethernet source must be distinct addresses of one family")
    return peer, source


def verify_route(route, links):
    peer, source = route
    if not any(addr.ip == source for addr in links.get("eth0", [])):
        raise ValueError("Expected OCPP source is missing from eth0")
    routes = json.loads(run("ip", "-j", "route", "get", str(peer), "from", str(source)))
    if not routes or routes[0].get("dev") != "eth0":
        raise ValueError("Route to the OCPP peer from its expected source does not use eth0")


def validate_profile(profile, interface, kind):
    if (get(profile, "connection.type") != kind
            or get(profile, "connection.interface-name") != interface
            or get(profile, "connection.master")):
        raise ValueError(f"Select an independent profile bound to {interface}")
    if kind == "802-3-ethernet" and any(
        get(profile, f"{family}.method") == "shared" for family in ("ipv4", "ipv6")
    ):
        raise ValueError("Shared Ethernet profiles cannot be selected")


BUS = "org.freedesktop.NetworkManager"
OBJECT = "/org/freedesktop/NetworkManager"
KEYFILES = Path("/etc/NetworkManager/system-connections")
SYSCTLS = Path("/etc/sysctl.d/70-gway-nm-uplink.conf")
STATE = Path("/var/lib/NetworkManager/gway-uplink-trial")


def bus(*args):
    return run("busctl", "--system", "call", BUS, OBJECT, BUS, *args)


def bus_identity():
    base = ("busctl", "--system", "call", "org.freedesktop.DBus",
            "/org/freedesktop/DBus", "org.freedesktop.DBus")
    return [run(*base, "GetId"), run(*base, "GetNameOwner", "s", BUS)]


def keyfiles():
    profiles = {}
    for row in nm("-g", "UUID,FILENAME", "--escape", "no", "connection", "show").splitlines():
        profile, _, filename = row.partition(":")
        profiles[profile] = Path(filename)
    return profiles


def managed_keyfile(path):
    if path.parent != KEYFILES or path.is_symlink() or not path.is_file():
        raise ValueError("Trial supports only persistent, local NetworkManager keyfiles")
    return path


def snapshot(path):
    if path.is_symlink():
        raise ValueError("Symbolic links are unsupported in the trial")
    if not path.exists():
        return None
    info = path.stat()
    return [base64.b64encode(path.read_bytes()).decode("ascii"), info.st_mode & 0o777,
            info.st_uid, info.st_gid]


def write_file(path, contents, mode, uid=0, gid=0):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        temporary = Path(stream.name)
        try:
            os.fchmod(stream.fileno(), mode)
            os.fchown(stream.fileno(), uid, gid)
            stream.write(contents)
            stream.flush()
            os.fsync(stream.fileno())
            temporary.replace(path)
            sync_directory(path.parent)
        finally:
            temporary.unlink(missing_ok=True)


def sync_directory(path):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def arp_settings(shared):
    if not shared:
        return {}
    return {
        f"net.ipv4.conf.{link}.{key}": value
        for link in ("eth0", shared[0])
        for key, value in (("arp_ignore", "1"), ("arp_announce", "2"))
    }


def sysctl_path(key):
    return Path("/proc/sys") / key.replace(".", "/")


def check_policy_slot(shared):
    if not shared:
        return
    _, lease, gateway, table, priority = shared
    routes = json.loads(run("ip", "-4", "-j", "route", "show", "table", "all"))
    for route in routes:
        if str(route.get("table")) == str(table) and (
            route.get("dev") != "eth0"
            or (route.get("dst"), route.get("gateway")) not in {
                (str(lease.network), None), ("default", str(gateway)),
            }
        ):
            raise ValueError("Selected route table is in use")
    for rule in json.loads(run("ip", "-4", "-j", "rule", "show")):
        if rule["priority"] == priority and (
            rule.get("src", "").removesuffix("/32") != str(lease.ip)
            or str(rule.get("table")) != str(table)
        ):
            raise ValueError("Selected routing rule priority is in use")


def guard_activation(changes):
    ethernet_changes = any(settings for _, interface, settings, _ in changes if interface == "eth0")
    if ethernet_changes and any(
        addr.version == 4 and addr.network.prefixlen == 32
        for addr in addresses().get("eth0", [])
    ):
        raise ValueError("Review existing eth0 IPv4 /32 ownership before reactivation")
    return ethernet_changes


def apply(changes, route, shared=None, fallback=None):
    ethernet_changes = guard_activation(changes)
    active = set(nm("-g", "UUID", "connection", "show", "--active").splitlines())
    for profile, interface, settings, create in changes:
        if not settings:
            continue
        if create:
            nm("connection", "add", "type", "ethernet", "ifname", interface,
               "con-name", f"GWAY eth0 {profile}", "connection.uuid", profile,
               *assignments(settings))
        else:
            nm("connection", "modify", "uuid", profile, *assignments(settings))
        if profile in active and interface != "eth0":
            nm("device", "reapply", interface)

    # Prefer the DHCP profile for the trial, then explicitly try the static
    # fallback when the DHCP activation cannot obtain usable IPv4.
    primary = changes[0][0]
    if ethernet_changes:
        try:
            nm("connection", "up", "uuid", primary, "ifname", "eth0")
        except ValueError:
            if fallback is None:
                raise
            nm("connection", "up", "uuid", fallback, "ifname", "eth0")
    links = addresses()
    check_overlap(links.get("eth0", []), links, shared)
    if shared:
        active = set(nm("-g", "UUID", "connection", "show", "--active").splitlines())
        if primary in active:
            verify_route((shared[2], shared[1].ip), links)
            defaults = json.loads(run("ip", "-4", "-j", "route", "show", "default", "dev", "eth0"))
            if not any(row.get("gateway") == str(shared[2]) for row in defaults):
                raise ValueError("Ethernet DHCP default does not match the reviewed gateway")
        elif fallback not in active:
            raise ValueError("Same-LAN policy requires the selected Ethernet lease or direct fallback")

    if route:
        verify_route(route, links)


def start_trial(config, changes, route, journal):
    if journal.exists():
        raise ValueError("Resolve the pending uplink trial before applying")
    shared = same_lan(config)
    check_policy_slot(shared)
    if guard_activation(changes):
        selected = {profile for profile, link, _, _ in changes if link == "eth0"}
        active = nm("-g", "UUID,DEVICE", "connection", "show", "--active").splitlines()
        if any(row.removesuffix(":eth0") not in selected for row in active if row.endswith(":eth0")):
            raise ValueError("The active Ethernet profile must be explicitly selected before replacement")
    if shared:
        for row in nm("-g", "UUID,DEVICE", "connection", "show", "--active").splitlines():
            profile, _, device = row.partition(":")
            if device == shared[0] and (
                (get(profile, "connection.type") == "802-11-wireless"
                 and get(profile, "802-11-wireless.mode") == "ap")
                or any(get(profile, f"{family}.method") == "shared" for family in ("ipv4", "ipv6"))
            ):
                raise ValueError("Same-LAN settings cannot be applied to an active AP or shared profile")
    arp = arp_settings(shared)
    contents = "".join(f"{key} = {value}\n" for key, value in arp.items()).encode()
    old_config = snapshot(SYSCTLS) if arp else None
    if old_config and base64.b64decode(old_config[0]) != contents:
        raise ValueError("Existing GWAY uplink sysctl configuration requires owner review")
    current = {key: sysctl_path(key).read_text().strip() for key in arp}
    if not any(entry[2] for entry in changes) and (not arp or old_config and current == arp):
        apply(changes, route, shared, config.get("direct_uuid"))
        return False
    profiles = keyfiles()
    backups = {}
    created = []
    for profile, _, settings, create in changes:
        if settings:
            if create:
                created.append(profile)
            else:
                path = managed_keyfile(profiles[profile])
                backups[str(path)] = snapshot(path)
    identity = bus_identity()
    interfaces = {link for _, link, settings, _ in changes if settings}
    if shared:
        interfaces.update(("eth0", shared[0]))
    known = set(nm("-g", "DEVICE", "device", "status").splitlines())
    devices = [
        bus("GetDeviceByIpIface", "s", link).split('"')[1]
        for link in sorted(interfaces & known)
    ]
    if not devices:
        raise ValueError("At least one selected device must be present for a trial")
    receipt = bus("CheckpointCreate", "aouu", str(len(devices)), *devices, "300", "0")
    checkpoint = receipt.split('"')[1]
    state = {
        "checkpoint": checkpoint, "bus": identity, "profiles": backups, "created": created,
        "sysctl_file": old_config, "sysctls": current,
    }
    write_file(journal, json.dumps(state).encode(), 0o600)
    try:
        if arp:
            write_file(SYSCTLS, contents, 0o644)
            for key, value in arp.items():
                sysctl_path(key).write_text(value)
        apply(changes, route, shared, config.get("direct_uuid"))
    except (OSError, ValueError, subprocess.TimeoutExpired, KeyError):
        finish_trial(journal, "rollback")
        raise
    return True


def checkpoint_present(state):
    if bus_identity() != state["bus"]:
        return False
    paths = run("busctl", "--system", "get-property", BUS, OBJECT, BUS, "Checkpoints")
    return f'"{state["checkpoint"]}"' in paths


def finish_trial(journal, action):
    state = json.loads(journal.read_text())
    live = checkpoint_present(state)
    if action == "confirm":
        if not live:
            raise ValueError("Trial checkpoint expired or NetworkManager restarted; run rollback")
        bus("CheckpointDestroy", "o", state["checkpoint"])
    else:
        if live:
            bus("CheckpointRollback", "o", state["checkpoint"])
        for profile in state["created"]:
            path = keyfiles().get(profile)
            if path is not None:
                managed_keyfile(path)
                nm("connection", "delete", "uuid", profile)
        for filename, saved in state["profiles"].items():
            contents, mode, uid, gid = saved
            write_file(Path(filename), base64.b64decode(contents), mode, uid, gid)
        if state["sysctls"]:
            saved = state["sysctl_file"]
            if saved:
                contents, mode, uid, gid = saved
                write_file(SYSCTLS, base64.b64decode(contents), mode, uid, gid)
            else:
                SYSCTLS.unlink(missing_ok=True)
                sync_directory(SYSCTLS.parent)
            for key, value in state["sysctls"].items():
                if sysctl_path(key).exists():
                    sysctl_path(key).write_text(value)
        nm("connection", "reload")
    journal.unlink()
    sync_directory(journal.parent)


def main():
    try:
        config = json.loads(sys.argv[1])
        action = sys.argv[2]
        if action == "plan":
            changes, _ = plan(config)
            print("profiles to change:", sum(bool(entry[2]) for entry in changes))
        elif action in {"apply", "confirm", "rollback"}:
            STATE.mkdir(mode=0o700, exist_ok=True)
            sync_directory(STATE.parent)
            with (STATE / "lock").open("a") as lock:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                journal = STATE / "pending.json"
                if action == "apply":
                    changes, route = plan(config)
                    changed = start_trial(config, changes, route, journal)
                    print("profiles changed; trial pending" if changed else "profiles current")
                else:
                    finish_trial(journal, action)
                    print("trial confirmed" if action == "confirm" else "trial rolled back")
        else:
            raise ValueError("Unknown uplink action")
    except (OSError, KeyError, TypeError, AttributeError, ValueError, subprocess.TimeoutExpired) as error:
        print(str(error), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
