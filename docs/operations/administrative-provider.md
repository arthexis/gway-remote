# Administrative operations through the existing provider relay

Watchtower authenticates the bearer, node and execute scope. Use the existing
provider_call verb over the pinned relay. The installed provider manifest can
opt a dedicated fixed executable into a single administrative_tool by adding
that tool name to its ordinary v1 fields. argv must contain the executable
alone. Install an immutable release path and its manifest under root-owned
directories. The registered tool must require execute and accept no arguments.
Discovery must be side-effect free. A missing or revoked registration denies
future calls. Remove the manifest before a rollback to an older reader.

Only the trusted execute relay supplies the request ID. The JSON-RPC ID
correlates submission and receipt. It is public metadata and cannot prove
identity. The provider must atomically claim the operation before mutation,
return a durable receipt on duplicate delivery, and resolve uncertainty by
status lookup. Never retry a mutation to obtain a status.

The process still runs as the configured installation account. Existing OS
policy governs access independently. This change installs no provider, sudo
rule, system service, timer, key or privilege. A locally invoked executable
cannot infer Watchtower authorization from its arguments, environment or RPC
ID. Never authorize root actions on that basis.

## Migration and Box

Upgrade the node protocol and provider reader first. Confirm the installed
account and the exact OS operation available to it before opting in. Keep the
previous registration until the replacement has passed offline admission.
Do not remove an existing safety check from an untrusted local entry point.

For Box the installed root-only receiver still requires its separate approval.
The existing execution account has no demonstrated authenticated handoff to it.
Do not register an executable that treats a local RPC ID as an owner order.
Integration needs an OS-authenticated relay endpoint, a pinned archive plan
and actual media custody. Retain the Reports continuity warning, archive-only
Kindle and no replay. Do not activate a backup through the installation job.
