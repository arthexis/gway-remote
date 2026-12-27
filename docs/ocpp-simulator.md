# Manual OCPP simulator installation

A merge or a successful simulator CI run never requests installation.
Retiring the ten-minute schedule removes up to 144 scheduled starts per day.
A successful unchanged-release poll used five GitHub API calls (PR, branch,
CI and two further branch reads), a temporary clone and release verification.
That path now consumes zero scheduled runner time and writes no checkout.
Actual historical frequency, duration and bytes depend on the runner.

Use the [standard deployment operation](mcp-node-deploy.md) only on explicit
operator request. Discover the installed provider and preview its pinned
revision. Its trusted checkout must correspond to that revision and its runner
must be the application's executable [deploy.sh](https://github.com/arthexis/ocpp-simulator/blob/main/deploy.sh).
If absent or mismatched, report the missing prerequisite. This repository
does not provision a simulator provider or grant new execution rights.

Submit node_deploy once and follow node_deploy_status by request ID. Report
the declared revision separately from any observed installed revision and
exit code. Lost correlation means unknown. A fresh explicit same-revision
request may invoke the installer again. The application validates releases,
updates links and owns recovery. Installation starts no charging session.
