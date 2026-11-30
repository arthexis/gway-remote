# Reports #300: repeatable acceptance, separate from live desktop consent

Owner request: remove repeated temporary-extension reloads, preserve revocation,
existing OAuth, tenant isolation and production. This is a reviewable design;
it does not claim the new tests or live acceptance have passed.

## Native desktop capture (independent)

The separate desktop provider is pinned to gway-001 and the existing arthe
identity. It has one execute-scope tool, desktop__capture, with no arguments.
It runs the fixed Wayland compositor executable without shell, input controls,
browser/profile access or caller-selected paths. One full desktop PNG at 0.5
scale, five-second limit, 180000-byte PNG cap, no files, no automatic retry.
PNG image content is returned only with the independent root-owned, revocable
grant; absent/expired consent fails closed. A live desktop can display private
data: do not use this tool to circumvent denied browser permission, inspect
credentials or automatically collect authenticated customer data. Do not publish
screenshots. The provider itself does not persist captures. Transport/client
retention is outside this provider and must be assessed before live approval.

Stage only with reviewed exact CI revision, explicit gway_desktop_authorize,
and the separate desktop-provider.yml playbook. No grant is created by default.
The operator may explicitly set gway_desktop_capture_authorize=true and
gway_desktop_capture_until to a UTC Unix epoch at most 1800 seconds in the future;
omitting the value preserves existing policy; setting it to 0 revokes.
The provider checks consent again before releasing image bytes. Never grant
automatically from a browser lease or from a test result. No new credentials.
Verify negative read-scope, absence/revocation and actual image transport on an
approved non-sensitive desktop before claiming live acceptance.

## Firefox persistence

Build the unsigned package directly from a reviewed Git commit:
`python -m gway_remote.browser_package --revision FULL_SHA --origin https://reports.example.test --output reviewed.xpi`.
Record SHA-256, extension version, ID and source commit. Package only the three
reviewed extension files with a single exact optional HTTPS origin. The bytes
are reproducible; the generated XPI is **unsigned**, not installable as a
normally trusted add-on. Use normal Firefox signing with the existing publisher
identity if available and a separately approved signed installation/update.
No new signing credentials, signature disabling, browser profile edits,
debugging ports or forced permission grants. If signed delivery is unavailable,
stop and record it as a release blocker. Native-only updates can change the
root-owned native messaging manifest and pinned provider independently without
altering the signed extension; version and sign only actual extension changes.
Verify compatible native protocol, signed artifact provenance and existing ID.
A persistent installed extension is not persistent consent: the existing
ten-minute tab/origin lease and all revoke conditions remain unchanged.

## Automated synthetic suite (Reports repository)

Reuse tests/test_active_session_browser.py's Chromium + intercepted
FastAPI TestClient transport. The entire network is intercepted; never connect
to live Reports, DNS, a charger or the existing authenticated Firefox profile.
Extend tests/test_dashboard_sql_pagination.py fixtures (existing SQL tests for
RFID scoping, pagination, deduplication, unknown/zero energy, last access and
escaping). Add one dedicated RFID browser scenario with:

- Two disjoint tenants with the same synthetic RFID, more than one history
  page, local/collector duplicate, zero energy, unknown energy and open session.
- Assert summary totals/count/last access/links against an independently
  calculated fixture oracle, across dashboard search, location and date filters.
- Follow the RFID link and assert exact card, chronological cumulative kWh,
  monotonic points, zero-energy flat point, omission of unknown energy, no
  duplicate counting and pagination with no overlaps or missing IDs.
- Assert history remains within allowed sources regardless of dashboard filters;
  test second isolated tenant and unauthorized direct history request. Never
  infer tenant isolation merely from a hidden column or absence of one string.
- Run at 1440x900, 768x1024 and 390x844; light/dark where supported. Check
  actual bounding rectangles, no document horizontal overflow, accessible
  graph/table, navigation and controls. Use synthetic screenshots only.
- Use bounded assertions/explicit waits, one test report per exact commit,
  no sleeps/polling loops or live fallbacks. Fail CI if required Chromium
  coverage is skipped in the designated browser job.

## Live acceptance (separate and still required)

Once the installed signed Firefox extension has explicit operator consent,
run only the already-reviewed browser status/snapshot and RFID history and
next-page controls. Verify page transitions and chart presence after each
fresh snapshot; stale references fail, no replay on uncertainty. Existing
provider does not expose chart values, filters or mobile layout; synthetic
CI covers those invariants, not customer runtime. If live evidence is
necessary for them, review narrow aggregate-only evidence additions before
use. A successful compositor screenshot does not authorize browser navigation
or replace the authenticated UI and tenant acceptance. Revocation remains
explicit, test native absence, then reconcile evidence in #300. No production
changes, AgentOps, live shell browser control or repeated accepted deployment.
