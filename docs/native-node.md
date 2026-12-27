# Native user node preview (#1270)

This review slice covers foreground registration and opt-in typed provider requests.
It is not a field rollout. Never enroll, install a tunnel, enable SSH or start
a game as part of CI. Actual acceptance requires separate approval.

| Surface | Existing Linux node | Windows preview |
| --- | --- | --- |
| Bootstrap | shell, Ansible, system packages | Python 3.11+ zipapp, no package manager or service |
| Identity | UID/GID, pwd, root-managed registry and mode bits | current user, private LocalAppData directory with protected DACL and atomic replacement |
| Runtime | systemd and POSIX paths | foreground console, Ctrl+C, absolute paths and Unicode argv |
| Transport | enrolled WireGuard and pinned SSH receiver | outbound HTTPS invitation, existing WireGuard and an optional pinned SSH provider relay |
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
attest SSH or register a new Watchtower transport.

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

## Authenticated provider acceptance after separate authorization

**Prerequisites.** Use an already approved WireGuard tunnel and an existing
restricted OpenSSH endpoint reachable only through that tunnel. If either is
missing, stop. No service, firewall, key installation or access grant is part
of the launcher. The foreground desktop and the SSH command must run as the
same non-elevated Windows installation user. This account and its private
directory are trusted. Do not share the profile with unrelated users.

1. Obtain approval for the exact device, tunnel key and test window. Use the
   Windows bootstrap above once. Verify the registered address and handshake.
   Verify the existing SSH host identity through the operator's attestation
   procedure and independently pin its fingerprint on Watchtower. Registration
   alone provides neither host attestation nor execution eligibility.
2. The operator must explicitly grant eligibility to that attested node and
   add the existing root-controlled SSH pin with windows_providers set to true
   in the nodes array. Use the canonical hostname and the same HostKeyAlias.
   Verify the existing Watchtower key is restricted to a single fixed forced
   command with absolute trusted paths, equivalent to
   `python.exe -I -S node.pyz receive`. Require the Watchtower tunnel source
   address and disallow PTY, forwarding, client environment overrides, shell
   access and other commands for this key. Do not interpolate client text.
   If these restrictions cannot be verified, leave the route disabled.
3. Install the approved Tabletop #33 package under the private directory.
   In the interactive desktop start `py -3.11 -I -S $node serve` for read-only
   use. The operator may separately authorize `serve --execute` for typed
   writes. Start with a read-only principal, discover tabletop and check only
   status. Verify the expected 25 tools for the reviewed #33 release. Confirm
   read admission rejects deck_deal without calling the editor.
4. Stop with Ctrl+C and verify that discovery fails. Resume with a new serve
   process and rediscover before any new request. In a separately authorized
   test session confirm Tabletop withholds private results while locked.
   The provider owns its live WTS checks and application policy. A status pong
   while locked is not permission to play. No automatic game startup.
5. Close the foreground process, remove the route and revoke test eligibility
   through the existing operator procedure. Stop the forced command before
   removing the archive. Never recycle a consumed bootstrap URL.

The SSH server authenticates the key. SSH_CONNECTION and SSH_ORIGINAL_COMMAND
are additional routing checks, not credentials. The gateway keeps its OAuth
admission and inventory checks. The Windows pin accepts discovery, provider_read
and provider_call only. The existing Linux file_upload path (#1271/#1274)
requires Linux staging semantics and remains unavailable here. Never use
the desktop exchange directory for uploads, package delivery or shell jobs.

One forced-command process exchanges one bounded JSON request and its observed
result with the foreground session via a temporary subdirectory in the private
profile. A new serve process creates a fresh random directory. No prior work
is drained. The sender removes transient data on return. Forced termination
may leave private temporary files. After stopping both processes, the user can
remove stale desktop-* directories and desktop.json without deleting identity.
There is no listener, automatic retry, application reservation or durable job
history. Incoming SSH stdin has a three-second budget. Local delivery expires
after eleven seconds. Each Windows provider wait checks cancellation and the
job closes on termination. A timeout or interruption can leave the application
outcome unknown. Never replay a write after an ambiguous exit.

Write IDs are consumed before dispatch and duplicates fail closed during that
desktop session. After 65,536 distinct write requests restart the session.
There is no cross-restart deduplication or result cache. Reconcile against
the provider before authorizing another write. An absent, malformed or
uncorrelated reply is never reported as success.

### Reproducible physical check (not run by CI)

Use an approved, non-production test window. Stop before issuance unless the
operator has verified the intended laptop, account, tunnel peer, host key and
exact release. Use a dedicated private known_hosts file containing only the
verified Ed25519 key under the node alias. Use an absolute path without spaces
on Watchtower. System host keys and automatic host-key updates are disabled for
this pin. A wildcard, unrelated second key or host alias mismatch must fail.
Use the existing key with a restricted, fixed command. Do not open an SSH
listener, forward a port or enable general execution to perform these checks.

After approval, in the Windows Remote checkout, use the private prompt exactly
once. Never save the URL in a variable, script, browser, ticket or transcript.

```powershell
py -3.11 -I scripts\install_native.py --bootstrap
$node = Join-Path $env:LOCALAPPDATA 'GWay Remote\node.pyz'
py -3.11 -I -S $node status
```

Expect registered=true and device matching the verified Windows hostname.
A local status result does not prove connectivity or SSH eligibility. If
already registered, skip bootstrap. From the approved Tabletop checkout use
the exact reviewed revision. The example is the tested Tabletop #33 revision.

```powershell
$rev = '13b2450c80957e43829e09d0077ccc3744cce5ff'
if ((git rev-parse --verify HEAD) -ne $rev) { throw 'Unexpected provider revision' }
py -3.11 -I -S .\install_provider.py --revision $rev --install
if ($LASTEXITCODE -ne 0) { throw 'Provider install failed' }
py -3.11 -I -S $node serve
```

Use only the approved read-only gateway client. Check the canonical
tabletop__status input schema lists the test node. Call it with
`{"node":"arth-thinkpad"}` only after confirming that exact target. Expect
a typed status result. With the editor closed, expect connected=false or an
explicit unavailability error. With a separately approved blank test Global,
expect connected=true only after a correlated pong. Confirm that locking the
desktop reports the locked session without returning private data. Do not
invoke game mutations or load a save. Ctrl+C must stop reception. Verify a
fresh request fails, restart serve and confirm fresh discovery and status.
A lost execute reply returns an error with outcome_unknown, the request ID
and retryable=false. Do not resubmit. Use simulated faults only for writes.

Record the two release SHAs, UTC time, test hostname, tool count, read-only
status, lock observation, stopped/reconnected outcomes and cleanup status.
Exclude URLs, keys, tokens, private paths, hand contents and raw replies.
Report any unverified prerequisite separately and stop on a mismatch.
