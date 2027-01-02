# Testing conventions

This repository uses Python 3.11 and **pytest** in CI. Existing `unittest.TestCase` tests remain supported.
Tests must be deterministic, hermetic, and runnable without a charger, network,
root privileges, installed systemd services, or developer credentials.

## Run tests

```sh
python3 -m pip install 'pytest>=8,<10'
python3 -m pytest tests -v --durations=0 --durations-min=0
```

Run `python3 -m tests.support.root_pytest` to reproduce the core CI step
for root-level `tests/test_*.py` modules with top-level test functions.
It runs each selected module through pytest, including parametrized cases.
Prefer the existing subsystem directories for new tests.

The default local pytest run explicitly deselects cases marked `ci_integration`
that require a capable CI test environment (Unix sockets, Ansible/ACL tools,
or dedicated isolated fixtures). Its report says **LOCAL SUITE ONLY**, not
complete coverage. The legacy `python3 -m unittest discover -s tests -v`
command remains supported and reports these cases as skipped locally.

GitHub Actions enables `GWAY_FULL_TESTS=1` for the existing CI jobs; those
cases retain their original fixture requirements and are not excluded by the
local selection. To run them locally only in a capable, isolated environment:

```sh
GWAY_FULL_TESTS=1 python3 -m pytest tests -v
GWAY_FULL_TESTS=1 python3 -m pytest tests -m ci_integration -v
```

Do not change sandbox permissions or use live infrastructure to satisfy test
prerequisites. Dedicated CI jobs continue to exercise optional fixtures.
The full Python 3.12 matrix retains exact discovery occurrence coverage and
keeps integration mode enabled across all three shards. Cross-revision
admission/rollback regressions remain available in their isolated,
explicitly opt-in test; retiring the historic benchmark/soak harness does
not retire those boundary checks.


Before a structural refactor, record the baseline with:

```sh
python3 -m unittest discover -s tests -v 2>&1 | tee /tmp/gway-remote-tests-before.log
```

Record discovered test count, test identifiers, failures, and wall-clock duration.
After moving files, compare identifiers and counts, not just the exit status.
Do not treat skipped or undiscovered tests as successful coverage.

## Naming and organization

- Name files `test_<subsystem>_<behavior>.py` when a single subsystem needs
  multiple modules. Existing names need not be changed solely for aesthetics.
- Use `TestCase` classes grouped by public behavior and methods beginning
  `test_`. A test name should describe a condition and expected result.
- Keep transport/API tests separate from command-dispatch contract tests.
- Prefer one subsystem per module; use subtests for a compact matrix of the
  same behavior, not for unrelated scenarios.
- Future subsystem directories must include `__init__.py` so standard-library
  discovery works consistently.

## Contracts and assertions

- Test observable outcomes, durable state, and security boundaries rather
  than private implementation steps when possible.
- Maintain one authoritative explicit allowlist test for the complete mobile
  command catalog. Other tests should assert only the commands they exercise.
- Never derive an expected security allowlist from the implementation under
  test. Keep forbidden commands and argument rejection independently asserted.
- Assert failure modes and non-effects (no execution, no writes, no leaks),
  not merely exception types or success-path values.
- Do not weaken assertions or remove tests to make CI green.

## Isolation and fixtures

- Use `tempfile.TemporaryDirectory` for files and SQLite databases; close
  handles and register cleanup immediately with `addCleanup` or context managers.
- Use `unittest.mock.patch` at the lookup site for time, subprocess, filesystem
  paths, GitHub clients, sockets, and service interactions.
- Use loopback ephemeral ports for in-process HTTP tests; always shut down
  servers and join threads. Never contact a real external endpoint.
- Restore environment variables and module globals after each test.
- Use fake clocks or controlled events instead of arbitrary sleeps.
- Share small fixtures through `tests/support` only when duplication warrants
  it; avoid a large fixture framework or shared mutable global fixtures.
- No tests may deploy, restart services, run Codex, use production databases,
  or perform privileged writes.

## Layers and CI

- **Unit:** pure behavior, mocked I/O, no external dependencies.
- **Contract:** stable CLI/API payloads, authorization, admission and explicit
  allowlists; local-only.
- **Integration:** multiple in-process components using isolated temporary
  resources; no real infrastructure.
- **Field validation:** explicit operator-authorized issues, never CI.

Keep the single local discovery command working while organizing tests.
CI runs pytest in one matrix job per subsystem and in the separate validation job.\nRun `python3 -m pytest tests -v --durations=0 --durations-min=0` for\nper-test timings locally. The optional `python3 -m tests.support.run_tests --group all`\nrunner remains available for unittest-compatible timing output.\nStructural checks live in `tests/support/test_architecture.py`.\nChanges to the suite must preserve all existing test coverage unless a
specific obsolete test is removed with a documented replacement.


## Stable trust boundaries for feature PRs (#586)

- Test public OAuth denial and write admission centrally at Watchtower; do
  not recreate its full bearer/scope suite for every internal provider.
- Test each new tool's *real* contract: registered operation, arguments,
  resources, state, concurrency, idempotency, non-effects and safe errors.
- Treat unchanged SSH keys, installed Linux identity and Ansible provisioning
  as existing architecture; do not require a fresh manual SSH audit for each PR.
- If a PR changes an external ingress, principal authority, transport, or
  privilege boundary, include targeted boundary regression tests.
- Stage B (#589) uses unscoped `provider_call` for execute and
  `provider_read` for read only when the node advertises that capability.
  Older receivers retain exact legacy scoped-read `provider_call` as a
  rollback fallback; public OAuth admission remains on Watchtower.
- Exercise both capability branches and mixed A/B revisions in hermetic tests,
  including live tool read-to-write reclassification, malformed and missing
  fields, unknown providers, wrong node identity and non-effects on denial.
  Preserve existing public OAuth regression tests. CI is not proof of an
  installed node or of successful production rollback.
- Stage C accepts A/B compatibility as its current endpoint (issue #586,
  comment 6921029829). Do not delete the fallback until an explicit minimum
  rollback revision is approved and demonstrated.

## Refactor sequence

1. TR1: document conventions and preserve baseline.
2. TR2: reorganize modules without changing test semantics.
3. TR3: consolidate fixtures and duplicated contracts.
4. TR4: strengthen behavioral, failure and security assertions.
5. TR5: add CI groups, timings and architecture enforcement.

TR1 deliberately makes no runtime, test or workflow changes.

## Immutable deployment artifacts (#1125 P2.2)

The shared stdlib-only `gway_remote/release_artifacts.py` resolves an exact
commit and reads only regular committed files from Git's tar archive. Working
tree changes, untracked files and generated bytecode are not CLI/runtime
inputs. Committed bytecode and unsafe archive entries are rejected.

- Receiver: retain the SHA-256 of the original Git tar as the package release
  directory identity. `SOURCE.json` next to the package binds the commit,
  original tar digest and file hashes. Existing release directories may gain
  this metadata only after all committed file bytes match; drift fails closed
  without replacing the package or switching its pointer.
- CLI: a checkout build uses Git; an installed build verifies the protected
  receiver's source manifest. Both generate the same deterministic zipapp.
  The stage-only playbook writes the same source manifest and checks the
  staged archive against its exact commit, without activating it.
- MCP: stage the exact reviewed commit including `deploy/mcp-bearer`, retaining
  the separate runtime, launcher, manifest wire format and guarded transitions.
  The standalone installed recovery supervisor needs no shared code import
  for journal reconciliation.
- The authorized CLI-only watch repair can explicitly rebuild from a protected
  legacy receiver without a manifest. It excludes local caches, does not
  certify a commit, and never creates a new receiver package or pointer.
  Existing protected receiver caches are not removed by packaging.

Run the hermetic archive, controller, CLI-pointer and MCP stage tests before
reviewing deployment changes. CI is not operational acceptance.

## Canonical CLI stage and optional reuse (#1125 P2.3)

Stage-only remains an explicitly supported operator mode, not a deployment
prerequisite or independent activation authority. The stage helper validates
the candidate privately, records the exact zipapp digest, probes it before
publication, and revalidates existing stages without rewriting them. Tests assert idempotence, rejection
of drift and symlinks, preservation of the receiver link, no stage publication
on failed probe, and refusal to reuse legacy/unverified stage bytes. Ordinary
CLI installation may reuse a matching protected stage only after the installed
receiver manifest is verified; otherwise it builds from the receiver. No
independent service, lock, deployment receipt or activation pointer is added.
