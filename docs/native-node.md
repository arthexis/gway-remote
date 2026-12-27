# Native user node preview (#1270)

This review slice covers foreground registration and local provider requests.
It is not a field rollout. Never enroll, install a tunnel, enable SSH or start
a game as part of CI. Actual acceptance requires separate approval.

| Surface | Existing Linux node | Windows preview |
| --- | --- | --- |
| Bootstrap | shell, Ansible, system packages | Python 3.11+ zipapp, no package manager or service |
| Identity | UID/GID, pwd, root-managed registry and mode bits | current user, private LocalAppData directory with protected DACL and atomic replacement |
| Runtime | systemd and POSIX paths | foreground console, Ctrl+C, absolute paths and Unicode argv |
| Transport | enrolled WireGuard and pinned SSH receiver | outbound HTTPS invitation, existing WireGuard handshake observation, local stdin only |
| Execution | Linux worker, process groups and selectors | typed MCP only, Windows Job Object, anonymous pipes and bounded waits |
| Metrics and lifecycle | Linux probes, systemd, deployment | status and handshake only, no Linux metrics, auto-start, firewall rule or deployment |

## Review commands

From a reviewed source tree in a non-elevated PowerShell session on a disposable
Windows test machine, run the following offline checks.

```powershell
py -3.11 -I scripts\install_native.py
$node = Join-Path $env:LOCALAPPDATA 'GWay Remote\node.pyz'
py -3.11 -I $node status
py -3.11 -I scripts\install_native.py --uninstall
```

Install again to replace only the archive. Stop foreground sessions first.
Uninstall retains identity.json and separately managed providers. For rollback,
install a previously reviewed checkout. Deleting a local file cannot revoke a
Watchtower registration. A pending identity is deliberately preserved on errors.

## One-action Windows bootstrap (P1.1)

Only after separate authorization, a Watchtower operator uses the existing
register command with the lowercase Windows hostname, --profile windows,
--windows-public-key and the previously approved public key of that user's
existing gway tunnel. Use a private, unrecorded terminal. The ordinary URL
has a #windows= fragment containing the exact archive SHA-256. Deliver the
whole URL through a trusted private channel. Never put it in a shell command,
browser history, log or ticket. There is no separate Windows token issuer.

The user runs one command with a reviewed copy of the standalone launcher.

```powershell
py -3.11 -I scripts\install_native.py --bootstrap
```

Paste the URL at the hidden prompt. The launcher requires a normal interactive
Windows account with read access to its existing WireGuard public key. It
fetches only from the approved HTTPS origin, refuses redirects, checks the
profile, local hostname, tunnel key and archive digest, then installs the
archive and redeems the URL at /v1/enroll. It never reads a private key.
The operator URL pins the package. The TLS origin supplies the server key.
Do not use a launcher or URL from an untrusted source.

Windows grants last at most 15 minutes. The same ledger transaction that
commits enrollment consumes the session. A failed download can be retried
before expiry. After interruption during enrollment inspect register status
before retrying. A committed but unacknowledged operation requires operator
reconciliation. Reissue explicitly with the approved key if an unused grant
expires. Do not renew into a Linux recipe. Offline reinstall preserves the
same identity without reusing a consumed URL. The launcher cannot set up a
new tunnel or elevate to access one.

## Registration and liveness

For later acceptance only, the register command takes the canonical node ID,
existing local WireGuard **public** key and independently verified Watchtower
public key, in that order. It prompts for a one-time invitation on the console.
The existing satellite client posts to the fixed HTTPS /v1/enroll route and
validates the response against both keys and the assigned tunnel parameters.
No private key is generated, read or imported here. A client must already own its
key. Use the same identity on retry. If the response was lost, verify enrollment
with the operator before retrying. Never reset trust automatically.

The monitor command observes the existing gway interface with the installed
WireGuard client. A handshake up to 180 seconds old is recent. Missing tools or
insufficient permissions yield unavailable or unknown. Monitoring backs off to
60 seconds, rechecks after resume and sends no synthetic heartbeat. The tunnel
must supply its own authenticated keepalive. Neither cached registration nor
a recent handshake grants execution. The preview cannot provision an adapter,
attest SSH, receive remote jobs or register a new Watchtower transport.

## Tabletop handoff (arthexis/gway-tabletop#32)

After Remote install, the local operator reviews the exact release. The provider
installer places a self-contained tabletop.pyz in the same private directory
and atomically publishes tabletop.json last. Remove the manifest first on
uninstall. Stop active sessions before replacing either file. Use UTF-8 JSON
up to 4096 bytes with exactly these keys.

```json
{"revision":"0123456789abcdef0123456789abcdef01234567","sha256":"0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef"}
```

Use the actual 40-character lowercase Git revision and lowercase archive digest.
The digest detects mismatches. Trust rests with the installing account, which
can change both files. No caller-defined paths, scope, argv or environment.
Remote starts the current Python with -I -S and the absolute archive path.
Bundle dependencies. Do not assume cwd, PATH or inherited credentials.
Windows forwards only SystemRoot. The provider owns loopback editor access,
session checks, typed errors, privacy and application policy.

Use UTF-8 newline-delimited JSON-RPC 2.0 on stdio, MCP 2025-03-26. Expect
initialize, notifications/initialized, tools/list and optionally tools/call.
Declare inputSchema of type object and readOnlyHint explicitly for safe probes.
Missing or ambiguous annotations require execute. Each session has 10 seconds,
256 KiB per message and on Windows a 512 MiB job with at most eight processes
including the launcher. EOF, timeout or cancellation ends the session. Do not
replay a mutation after an uncertain outcome.

The local rpc command reads one trusted console request (64 KiB maximum).
It accepts provider_list, provider_select and provider_read. Only an explicit
local rpc --execute permits provider_call. Never expose stdin to an untrusted
stream. Watchtower remains responsible for OAuth and authenticated routing.
Example discovery request for a synthetic fixture:

```json
{"node":"test-node","request_id":"0123456789abcdef0123456789abcdef","operation":"provider_list"}
```

Use the returned provider tabletop and a live declared tool with arguments
for provider_read. Successful replies carry node, request_id and result.
No provider is installed by default. Test with a simulated editor before any
physical acceptance. No additional registry service, reservations or ledger.
