# ABB-local deployments

The public GWay Remote repository has a dedicated `ocpp-abb-1` runner
registered as Linux X64. The ABB jobs execute only from the repository's
`main` workflow, not on PR events. Require workflow approval for all external
contributors in repository settings; a runner label only routes a job and is
not a permission boundary. Never run PR-controlled inputs, code or artifacts
on this host.

## Verify the cutover without deploying

- **OCPP Reports:** dispatch **Deploy OCPP to ABB** from GWay Remote `main`,
  with `repository=ocpp-reports`, `mode=preview` and an empty
  `expected_reports_sha`. The Reports job must run on `ocpp-abb-1` and print
  the existing checkout SHA and service states; the CSMS job must be skipped.
- **Arthexis:** dispatch **Reconcile Arthexis main on ABB** from GWay Remote
  `main` with `preview_only=true`, with both recovery inputs unset. When
  admission finds a passing Arthexis revision, the ABB job must report
  `ARTHEXIS_ABB_PREVIEW` without staging or submitting any deployment. If CI or
  main admission is stale, the job intentionally does not exercise ABB.
- Neither preview updates application checkouts, submits deployments,
  restarts services, or contacts `gway-001` over SSH. Keep live service and
  release verification separate from source CI.

**Merge is operationally significant:** the existing Arthexis schedule can
begin using the new ABB route as soon as this is on GWay Remote `main`. Get
cutover approval first; a preview dispatch cannot run the changed workflows
on a feature branch.

## Deploy Reports when approved

Dispatch Reports **CI** on `ocpp-reports` `main` and wait for the latest run
for the exact intended SHA to complete successfully. Then dispatch **Deploy
OCPP to ABB** with `repository=ocpp-reports`, `mode=deploy` and
`expected_reports_sha` set to that full SHA. If Reports main moved, return to
CI rather than deploying a moving ref.

The job uses the existing Reports checkout and `./deploy.sh --watchtower`.
It shares the ABB deployment lock and verifies the active release symlink,
collector, ingest, admin dashboard and unchanged CSMS process. CSMS deploy
and read-registration continue to use 001's pinned SSH route. Arthexis
retains its exact-main admission, deployment broker, recovery semantics and
OCPP verification. Do not dispatch a duplicate deployment; reconcile the
existing run and active release before deciding how to recover.
