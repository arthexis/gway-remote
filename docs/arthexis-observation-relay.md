# Arthexis external task observation relay (#1092)

Paired with arthexis/arthexis#814 and #815. The public refresh command
accepts only the Arthexis execution ID and explicit ABB node. Existing
OAuth read and execute admission must resolve the same principal. The
Arthexis read plan checks the current owner association, current wait,
repository binding, cadence and tail. Watchtower independently resolves
the exact gway-001 AgentOps read-only task_status declaration and calls
it once via pinned SSH (existing 15 second SSH timeout). No submit,
cancel, retry, credential or delegated authorization is introduced.

The gateway forwards bounded evidence through the existing owner-bound
execute relay, never through public receipt arguments. The consumer
rechecks the owner epoch, identity, freshness and tail before appending.
A single in-process refresh is admitted at a time; timeout records
unreachable without retry; denial, malformed or mismatched replies fail
closed. The source read remains read-only; the ledger append is correctly
execute-classified. The previous complete catalog versions remain valid.

This is a one-shot relay, not an autonomous worker. The Feed's current
AgentOps event contract does not carry full task-status evidence or an
application-authorized triggering identity. Do not install another timer,
reuse a ChatGPT bearer or issue a service credential. Automatic delivery
requires a separately verified existing event and owner admission path.
Keep both changes staged until paired CI and approved ordinary activation.
