# Offline historical fault reconciliation (#1229)

This module reads reviewed exports only. It cannot query, rotate or purge a
journal. It does not install anything or change the recorder, its replay cursor,
its 90-day policy, its 20,000-row cap or its capacity watermark. The historical
destination is **separate** from the operational database. It holds one private
sanitized row per distinct classified identity, including events present today
that would expire later. There is no automatic archive expiry. Obtain explicit
approval for its custody, retention period and disposal before importing.
Never substitute this archive for the running database.

## Prepare under separate authority

1. Independently inventory all immutable source journal files, hashes, boot
   ranges, sequence continuity, cursor boundaries and verification results.
   Reconcile these against the intended time interval and known gaps. The
   earlier partial scan and lower bound of 169 missing events are not a
   baseline for completeness. Stop on uncertainty. Do not use this workflow
   as permission to access a node, prepare real exports or remove anything.
2. In a private offline workspace use complete newline-terminated UTF-8 journal
   JSON records with the recorder's FIELDS plus __CURSOR and
   __REALTIME_TIMESTAMP (microseconds UTC). Preserve trusted metadata, order
   and full messages. Name consecutive chunks 000001.jsonl, 000002.jsonl, etc.
   Limit lines including LF to 128 KiB, chunks to 16 MiB. Never split a line.
   Unsupported binary, missing or ambiguous fields require investigation.
3. Bind an independently reviewed inventory to that source evidence. The JSON
   file (at most 1 MiB) lives beside the chunks. Pin its exact SHA-256 outside
   the export. Example shape for one chunk, with a placeholder hash

       {"node":"gway-001","segment_count":1,"records":2,"segments":[
         {"offset":0,"records":2,"min_us":100,"max_us":200,"sha256":"<64 lowercase hex digits>"}
       ]}

   Offsets are contiguous zero-based record positions. Use actual time extrema
   even on clock rollback. Verify total records, chunk hashes and boundaries
   against the independent inventory, not just the files that happen to exist.
   A pin proves the reviewed export was replayed. It cannot detect omissions
   before export or certify journal continuity by timestamps alone.
4. Use a consistent closed SQLite snapshot of the recorder, with no sidecars.
   Keep all inputs immutable. Use an exclusive private destination directory
   outside the source directory on reliable storage. No concurrent writers.
   Run from the reviewed source checkout, recording its revision.

## Run and review

In Bash, set PIN to the independently approved inventory digest. Keep the
reports private. The default mode is plan.

```bash
umask 077
args=(--inventory export/inventory.json --pin "$PIN" --snapshot input/faults.sqlite3 --archive private/history.sqlite3)
python3 -m gway_remote.fault_history plan "${args[@]}" > plan.json
# Only after review and separate authorization
python3 -m gway_remote.fault_history import "${args[@]}" > import.json
python3 -m gway_remote.fault_history verify "${args[@]}" > verify.json
```

Review each exit status before proceeding. Both plan and verify are read-only.
Import validates every segment before writing, then commits rows and checkpoint
together by segment. Repeat with identical inputs after interruption. It
re-scans the source and checks the committed prefix before skipping writes.
If SQLite needs crash recovery (sidecar present), preserve the files and obtain
offline recovery review first. Never remove sidecars or reset checkpoints to
force success. A fresh import with no classified events stores only schema
and reconciliation state.

Compare source digest, expected/observed counts, segment times, hashed cursors,
live digest, classified occurrences, duplicates and unique identities.
Unclassified records are excluded by the existing classifier. Invalid records
are unresolved. One record may emit several events. Unique equals already_live
plus missing_live. Expired missing rows are counted before testing the live
capacity floor. The expiry estimate uses the reported wall-clock cutoff.
Pending counts unique archive gaps, imported counts newly committed rows this
run. Existing live events do not reduce archive requirements. Compare
events_sha256 with archive_sha256 and both SQLite integrity results.
For independent reproduction hash key-sorted rows (key, epoch_us, boot, unit,
kind, detail), each encoded with Python json.dumps defaults except compact
separators, followed by LF. Cursor digests use fault_retention.digest.

Only a successful independent verify can claim coverage of the pinned export.
Any error, missing report, conflict, unverified chunk, nonzero pending count,
recorded live capacity loss, or failed integrity check blocks acceptance.
Counters on failed scans may be partial. Archive bounds are 20,000 rows and
64 MiB of SQLite pages, with an analysis ceiling of 80,000 unique events.
Stop and review capacity separately on overflow. Never prune to fit.
No result authorizes deletion. Require independent original-source continuity,
verified durable custody and separate explicit approval before any later cleanup.
