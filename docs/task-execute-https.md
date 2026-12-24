# AgentOps execute transport on gway-001

HTTPS is a transport, not an authorization scope. The exact, explicitly
addressed task-status lookup can use the private HTTPS read handler even when
the gateway already admitted that lookup under execute scope. The live read
declaration and receiver capability still have to match; the original transport,
scope, and validation are unchanged if the HTTPS request was not dispatched.

The first typed mutation supported on this transport is `agentops__task_cancel`.
It requires the existing execute grant, its live execute declaration, an exact
32-hex task ID, the existing node-local remote-task policy, and the pinned
mutually authenticated Watchtower ↔ gway-001 channel. Both endpoints must
independently opt in with `GWAY_AGENTOPS_STATUS_TASK_CANCEL=1` on top of the
existing v3 task transport. The new flag is **off by default**. Neither endpoint
accepts a caller-supplied provider, scope, executable, command, target path, or
additional arguments over this path. Principal-bound operations stay out.
There is no fallback to SSH or retry after delivery is possible; a timeout is
an uncertain result and should be reconciled by reading the task status, not
by retrying the cancellation blindly.

Do not enable production writes based on transport tests. Pilot with a synthetic
task first, verify authorized cancellation and read-only rejection, and verify
the same task state after a simulated lost response. Review later write actions
individually for reauthorization, receipt and deduplication behavior. Shell
access and other operations remain on their existing paths.
