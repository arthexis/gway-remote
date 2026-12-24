# GitHub health evidence and storage (#1207)

The hourly collector keeps checking GitHub and runs every alert classifier on
each successful complete survey, including time-dependent PR and workflow
thresholds. The current snapshot carries the actual completion time and all
current alert evidence; a failed collection leaves the previous snapshot alone.
It is validated and atomically published once, without a second staging copy.

SQLite observations remain historical evidence: only a changed repository
payload is appended. Elapsed PR age is computed from its source update
timestamp, so the advancing number alone does not constitute changed evidence.
Unknown versus known age is still distinguished. Any changed head, run, status,
review, scope or other evidence is retained. Existing rows and alert episodes
are untouched; an additive repository/time index bounds lookup cost. A
rollback to the previous collector can still append observations normally.

Persist PR candidate first-seen state and the actual alert-opening/closing
transitions. The legacy candidate last_seen field is the time of the latest
persisted transition, not a fabricated heartbeat; use the current validated
snapshot completion time for the freshness of a successful survey. No age
threshold is suppressed by deduplication.

The disposable regression proves identical surveys result in no new durable
WAL pages, while threshold crossings and actual evidence changes persist.
One small fresh snapshot per complete hourly check is intentional. Historical
database retention, other diagnostic streams, and operational write-delta
acceptance remain distinct actions; no live files are pruned.
