# Opt-in 001 fault retention pilot (#1204)

The existing journal remains intact until an explicitly authorized maintenance
window. The normal deployment, CI and Ansible defaults do not install this
pilot. Do not enable it on any other host.

## Design and acceptance

- The main system journal stays in RAM with a 64 MiB target. Preserve the old
  persistent files; switching Storage to volatile must not vacuum, delete or
  flush them away. Continue to consult the existing Watchtower health state and
  private monitor files in /run. Their schemas and all deployment and watchdog
  controls are unchanged.
- The separate recorder follows the trusted journal for the current boot.
  It accepts priority 0–3, explicitly classified hardware failures even below
  that severity, and exceptional structured reports by the existing user power
  monitor (1 s I/O latency, 4.5 s scheduling gap, watchdog margin <=6 s,
  active undervoltage/thermal flags). These are diagnostic capture thresholds,
  not deployment policy. Repeated structured storage peaks are deduplicated.
  Each retained event carries boot identity and UTC time. Routine input does
  not write a checkpoint. Faults are committed in batches at most one second
  apart normally; an abrupt reset or blocked storage can still lose evidence.
- The root-owned service uses a dynamic user, journal-read group, private
  state directory, no devices or network, no privilege to change journald,
  no watchdog access. The record contains bounded local error text; do not
  forward raw data from this private store. Retain at most 90 days and 20,000
  records; the capacity table reports earlier expiry from the row cap, while
  a disk-full error fails the service visibly. The SQLite file has a 64 MiB
  page limit. Normal success is silent; no full-log replica.
- Validate synthetic faults, normal traffic exclusion, boot separation,
  repeated rolling peaks, retention, replay and capacity locally. The hosted
  fixture does not establish real boot persistence or SD-write savings.

## Activation and rollback (separate, supervised maintenance)

1. Inspect the effective journald configuration and current active recorder
   revision; record a baseline of host sectors, journald cgroup writes,
   monitor health, variance and free RAM. Confirm the approved maintenance
   lock, healthy idle node, intact verified backup, and no competing operation.
   Confirm any required security/audit retention before reducing the journal.
2. Install only the reviewed recorder module as
   /usr/local/lib/gway-remote/fault_retention.py (root-owned, 0644), and the
   reviewed service in /etc/systemd/system (0644). Do not apply the volatile
   drop-in yet. Confirm both paths are new or exactly the reviewed content;
   never silently replace an unrelated local service. Verify the unit with
   systemd-analyze, daemon-reload, enable/start only the recorder, verify it
   is active and its private database is initialized with integrity OK. Verify
   its dynamic user can read the journal and its captured history matches
   expected error events, without creating an artificial hardware fault.
3. Only after that readback and explicit approval, install
   99-gway-001-volatile.conf in /etc/systemd/journald.conf.d, root-owned 0644.
   Record the exact previous drop-ins and verify the effective policy;
   if another later conflicting drop-in exists, stop rather than overwrite.
   Restart only systemd-journald as part of the authorized maintenance window.
   No restart of a charger, network, watchdog, or node; never vacuum historical
   persistent archives. Verify volatile journal writes, active recorder after
   journal restart, ordinary logs still visible, intact old archives, service
   health and unchanged watchdog=15s. If any evidence cannot be verified,
   rollback rather than proceeding.
4. Rollback: remove only the newly installed, hash-matching pilot drop-in
   (or restore its previously recorded exact bytes if applicable), restart only
   journald during the approved window, verify the original effective
   configuration and live journal, then disable/stop only the recorder if
   requested. Keep the private database and original journal archives.
   Revalidate health and lock release. Do not delete records or alter a
   pre-existing custom unit.
5. Compare matched passive observation intervals (no write stress, no reboot).
   Calculate host and cgroup SD deltas separately, without adding them together.
   Record actual savings and evidence gaps; retain the fault database across
   a future ordinary reboot and verify replay. Do not claim physical
   flash wear or guaranteed preservation of a pre-reset event.
