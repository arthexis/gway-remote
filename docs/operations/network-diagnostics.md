# Read-only network diagnostics

The former standalone network observation package is superseded by
`gway-remote network`. Existing default human and JSON outputs remain unchanged:
`gway-remote network --json` returns the same v1 fields and three fixed interfaces.

Use `gway-remote network --topology --json` to include physical carrier and
the IPv4 default route. Add `--interface wg0` (repeatable, up to 32 names)
to query additional interfaces while retaining the three baseline keys.
Additional interfaces imply topology mode. Interface names are validated
before filesystem access.

Carrier is true/false when the kernel reports 1/0 and null when absent
or unavailable. It differs from administrative up. IPv4 addresses remain
available even when carrier is down. Default interface and gateway reflect
the first valid IPv4 default route in kernel order; either may be null
and an on-link route has no gateway. This is not policy-routing evaluation.

Legacy `gway network ip INTERFACE` and `carrier INTERFACE` consumers can
select that interface's ipv4/carrier fields. The old scalar aliases
`wlan0-ip`, `eth0-ip`, `wlan0-carrier`, `eth0-carrier` are not registered
in GWay by this change; migrate verified consumers explicitly.
No network configuration, route, service or WireGuard changes are made.
