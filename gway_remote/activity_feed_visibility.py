"""Read projection over canonical UTC receipts. No producer-controlled TTL."""

# This index also covers historical rows without rewriting their payloads.
PAIR_INDEX = """
CREATE INDEX IF NOT EXISTS feed_pairs ON events(
    producer, source, category, json_extract(payload,'$.data.node'),
    json_extract(payload,'$.data.correlation_id'), json_extract(payload,'$.type'), seq)
"""

# Match only explicit transitions within the same authenticated stream.
# A recovery that precedes the incident on either clock is inconclusive.
_RESOLUTION = """
SELECT r.received_at FROM events r
WHERE r.producer=e.producer AND r.source=e.source AND r.category=e.category
  AND json_extract(r.payload,'$.data.node') IS json_extract(e.payload,'$.data.node')
  AND json_extract(r.payload,'$.data.repository') IS json_extract(e.payload,'$.data.repository')
  AND json_extract(r.payload,'$.data.correlation_id') IS json_extract(e.payload,'$.data.correlation_id')
  AND json_extract(r.payload,'$.type') = CASE
    WHEN e.category='fleet' AND kind='fleet.contact_unknown' AND node IS NOT NULL
      THEN 'fleet.contact_restored'
    WHEN e.category='fleet' AND kind='fleet.registration_removed' AND node IS NOT NULL
      AND operation IS NOT NULL THEN 'fleet.registration_removal_verified'
    WHEN e.category='deployment' AND operation IS NOT NULL
      AND kind IN ('deployment.failed','deployment.uncertain','deployment.rollback_started',
                   'deployment.rollback_failed') THEN 'deployment.rollback_verified'
  END
  AND (r.severity='success' OR (kind='fleet.contact_unknown' AND r.severity='info'))
  AND r.seq > e.seq AND r.received_at >= e.received_at
  AND json_extract(r.payload,'$.time') > json_extract(e.payload,'$.time')
ORDER BY r.seq LIMIT 1
"""

# Only fold routine steps. Look outside the cursor range so a terminal on
# the first page cannot make its acceptance reappear on the second page.
_SUMMARY = """
SELECT 1 FROM events r
WHERE r.producer=e.producer AND r.source=e.source AND r.category=e.category
  AND json_extract(r.payload,'$.data.node') IS json_extract(e.payload,'$.data.node')
  AND json_extract(r.payload,'$.data.repository') IS json_extract(e.payload,'$.data.repository')
  AND json_extract(r.payload,'$.data.correlation_id') = e.operation
  AND json_extract(r.payload,'$.type') = CASE e.category
      WHEN 'agentops' THEN 'agentops.finished' ELSE 'deployment.verified' END
  AND (r.severity='success' OR (e.category='agentops' AND r.severity='info'))
  AND (e.kind='agentops.accepted' OR r.seq > e.seq)
"""

# Keep the six fractional digits. SQLite datetime() alone rounds them.
PROJECTION = f"""
WITH typed AS (
  SELECT *, json_extract(payload,'$.type') AS kind,
         json_extract(payload,'$.data.node') AS node,
         json_extract(payload,'$.data.correlation_id') AS operation
  FROM events
), policy AS (
  SELECT e.*, CASE
    WHEN severity IN ('warning','error') OR kind='fleet.registration_removed'
      THEN ({_RESOLUTION})
    -- Skip indexed terminal lookups altogether for old routine history.
    WHEN category='agentops' AND received_at <= ?
      AND kind IN ('agentops.accepted','agentops.finished') THEN 'hidden'
    WHEN operation IS NOT NULL AND
      ((category='agentops' AND kind IN ('agentops.accepted','agentops.finished'))
       OR (category='deployment' AND kind IN ('deployment.started','deployment.activated','deployment.verified')))
      AND EXISTS ({_SUMMARY}) THEN 'hidden'
    WHEN category='agentops' AND kind IN ('agentops.accepted','agentops.finished') THEN received_at
    WHEN category='fleet' AND kind IN ('fleet.contact_restored','fleet.recovered','fleet.identity_verified')
      THEN received_at
    WHEN category='deployment' AND kind='deployment.skipped' THEN received_at
    WHEN severity='success' AND ((category='deployment' AND kind IN
      ('deployment.verified','deployment.rollback_verified')) OR
      (category='fleet' AND kind='fleet.registration_removal_verified')) THEN received_at
  END AS anchor FROM typed e
), projected AS (
  SELECT *, CASE WHEN anchor='hidden' THEN ''
    WHEN anchor IS NOT NULL THEN date(substr(anchor,1,10),
      CASE WHEN category='deployment' AND kind!='deployment.skipped'
        OR kind IN ('fleet.registration_removed','fleet.registration_removal_verified')
        THEN '+7 days' ELSE '+1 day' END) || substr(anchor,11)
    END AS visible_until
  FROM policy
)
"""
