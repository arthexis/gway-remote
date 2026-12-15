"""Read-only, stable local network observations for the appliance interfaces."""
from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
import ipaddress
import json
import re
import subprocess

INTERFACES = ("eth0", "wlan0", "wlan1")
SYS_NET = Path("/sys/class/net")


def _read(path: Path) -> str | None:
    try:
        return path.read_text(encoding="ascii").strip() or None
    except (OSError, ValueError, UnicodeError):
        return None


def _ipv4_addresses(*, interfaces=INTERFACES, command: tuple[str, ...] = ("ip", "-4", "-j", "address", "show")) -> dict:
    """Read only local interface addresses; never modify routing or links."""
    try:
        process = subprocess.run(command, capture_output=True, text=True, timeout=3, check=False)
        if process.returncode != 0 or len(process.stdout) > 262144:
            return {}
        entries = json.loads(process.stdout)
        if not isinstance(entries, list):
            return {}
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return {}
    addresses = {}
    for item in entries:
        if not isinstance(item, dict) or item.get("ifname") not in interfaces:
            continue
        values = []
        for address in (item.get("addr_info") if isinstance(item.get("addr_info"), list) else []):
            if not isinstance(address, dict) or address.get("family") != "inet":
                continue
            value = address.get("local")
            try:
                parsed = ipaddress.IPv4Address(value)
            except (ValueError, ipaddress.AddressValueError):
                continue
            if str(parsed) not in values:
                values.append(str(parsed))
        addresses[item["ifname"]] = values
    return addresses


def interface_name(value: str) -> str:
    """Validate a bounded Linux interface name before accessing sysfs."""
    if (not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9_.:-]{1,15}", value)
            or value in (".", "..")):
        raise ValueError("invalid interface name")
    return value


def _default_route() -> tuple[str | None, str | None]:
    """First valid IPv4 default route in kernel order; no configuration changes."""
    try:
        process = subprocess.run(("ip", "-4", "-j", "route", "show", "default"),
                                 capture_output=True, text=True, timeout=3, check=False)
        if process.returncode or len(process.stdout) > 262144:
            return None, None
        routes = json.loads(process.stdout)
        if not isinstance(routes, list):
            return None, None
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return None, None
    for route in routes:
        if not isinstance(route, dict) or route.get("dst") != "default":
            continue
        try:
            dev = interface_name(route.get("dev"))
            gateway = route.get("gateway")
            if gateway is not None and not isinstance(gateway, str):
                continue
            gateway = str(ipaddress.IPv4Address(gateway)) if gateway is not None else None
        except (TypeError, ValueError):
            continue
        return dev, gateway
    return None, None


def inspect(*, sys_net: Path = SYS_NET, addresses: dict | None = None,
            extra_interfaces=(), topology=False) -> dict:
    """A missing interface is different from a down interface or no IPv4."""
    if len(extra_interfaces) > 32:
        raise ValueError("at most 32 extra interfaces")
    names = tuple(dict.fromkeys((*INTERFACES, *(interface_name(n) for n in extra_interfaces))))
    extended = topology or bool(extra_interfaces)
    if addresses is None:
        addresses = _ipv4_addresses(interfaces=names) if extra_interfaces else _ipv4_addresses()
    interfaces = {}
    for name in names:
        path = sys_net / name
        present = path.exists()
        state = _read(path / "operstate") if present else None
        flags = _read(path / "flags") if present else None
        try:
            up = bool(int(flags, 0) & 1) if flags is not None else False
        except ValueError:
            up = False
        mac = _read(path / "address") if present else None
        interfaces[name] = {
            "present": present,
            "up": up,
            "operstate": state,
            "ipv4": addresses.get(name, []) if present else [],
            "mac": mac,
        }
        if extended:
            carrier = _read(path / "carrier") if present else None
            interfaces[name]["carrier"] = {"0": False, "1": True}.get(carrier)
    report = {
        "schema": "gway-remote/network/v1",
        "checked_at": datetime.now(timezone.utc).isoformat(),
        "interfaces": interfaces,
    }
    if extended:
        report["default_interface"], report["default_gateway"] = _default_route()
    return report


def format_network(report: dict) -> str:
    lines = ["Local network interfaces (read-only)"]
    for name, item in report["interfaces"].items():
        if not item["present"]:
            lines.append(f"{name}: absent")
            continue
        addresses = ", ".join(item["ipv4"]) or "no IPv4"
        lines.append(f"{name}: {'up' if item['up'] else 'down'} "
                     f"({item['operstate'] or 'unknown'}), {addresses}")
    if "default_interface" in report:
        for name, item in report["interfaces"].items():
            carrier = item["carrier"]
            lines.append(f"{name} carrier: " + ("unknown" if carrier is None else "up" if carrier else "down"))
        lines.append(f"Default interface: {report['default_interface'] or '-'}")
        lines.append(f"Default gateway: {report['default_gateway'] or '-'}")
    return "\n".join(lines)
