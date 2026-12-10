"""Plan and converge explicitly selected NetworkManager uplink profiles."""

import ipaddress
import json
import subprocess
import sys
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


def check_overlap(ethernet, links):
    for link, others in links.items():
        if link == "eth0":
            continue
        for addr in ethernet:
            if any(addr.version == other.version and addr.network.overlaps(other.network)
                   for other in others):
                raise ValueError(f"Ethernet address prefix overlaps {link}")


def plan(config):
    allowed = {
        "ethernet_uuid", "wifi", "ethernet_metric", "direct_address", "direct_uuid",
        "routed_peer", "routed_source",
    }
    if config.keys() - allowed:
        raise ValueError("Unknown uplink configuration field")
    route = routed_probe(config)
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


def apply(changes, route):
    checkpoints = run(
        "busctl", "--system", "get-property", "org.freedesktop.NetworkManager",
        "/org/freedesktop/NetworkManager", "org.freedesktop.NetworkManager", "Checkpoints",
    )
    if not checkpoints.startswith("ao ") or checkpoints == "ao 0":
        raise ValueError("Apply requires an active NetworkManager checkpoint")
    ethernet_changes = any(settings for _, interface, settings, _ in changes if interface == "eth0")
    if ethernet_changes and any(
        addr.version == 4 and addr.network.prefixlen == 32
        for addr in addresses().get("eth0", [])
    ):
        raise ValueError("Review existing eth0 IPv4 /32 ownership before reactivation")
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
    fallback = changes[1][0] if len(changes) > 1 and changes[1][1] == "eth0" else None
    if ethernet_changes:
        try:
            nm("connection", "up", "uuid", primary, "ifname", "eth0")
        except ValueError:
            if fallback is None:
                raise
            nm("connection", "up", "uuid", fallback, "ifname", "eth0")
    links = addresses()
    check_overlap(links.get("eth0", []), links)
    if route:
        verify_route(route, links)


def main():
    try:
        config = json.loads(sys.argv[1])
        changes, route = plan(config)
        if sys.argv[2] == "apply":
            apply(changes, route)
            print("profiles changed" if any(entry[2] for entry in changes) else "profiles current")
        else:
            print("profiles to change:", sum(bool(entry[2]) for entry in changes))
    except (KeyError, TypeError, AttributeError, ValueError, subprocess.TimeoutExpired) as error:
        print(str(error), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
