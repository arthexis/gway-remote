"""Bounded recovery of the pre-create failure during the 823 cutover (#1067)."""
from contextlib import closing
import hashlib
import os
from pathlib import Path
import sqlite3

from .android_release_candidate import EXTERNAL_REPOSITORY, require

# The reviewed command and full traceback prove the FIRST fresh() failed at
# line 437 of 93e4c9af, before gh release create. No other failure qualifies.
REQUEST = "0ce81d44409d87bf3d7d9cc3f87f80b8"
COMMAND_HASH = "e9433925d0088b6f20526e47ec29a732478f059cadfe1f3e59eb2eaf62cc1302"
OUTPUT_HASH = "0124dab2390e5820221415504e68e48a7e87381f39e33b53ec3368fdb26528b4"
EXPECTED = {
    "candidate_id": "9d7896c615bf6449b3f16be3f3ae24a1aaea2fe101ec28205cdce07d937bd39b",
    "version_code": 823,
    "destination": EXTERNAL_REPOSITORY,
    "source_sha": "1afe8436cb5a8f19e8fc9a4e5c1ebf764936c67b",
    "publication_revision": "93e4c9af0810eca63648728305cbeaf093f452d6",
    "approval_run": 51171421099,
    "apk_sha256": "30dce74e3c1a65e12ba64e0d700bcdd24c78643a36afb74401238748f40e2835",
}


def _receipt():
    db = Path("/var/lib/gway-remote-exec-arthe/jobs.sqlite3")
    require(db.is_file() and not db.is_symlink() and db.stat().st_uid == os.getuid(),
            "precreate_untrusted_jobs")
    with closing(sqlite3.connect(db.as_uri() + "?mode=ro", uri=True)) as conn:
        return conn.execute(
            "SELECT command,output FROM jobs WHERE id=? AND node='gway-001' "
            "AND status='failed' AND exit_code=1 AND truncated=0 AND cancel_requested=0 "
            "AND finished_at IS NOT NULL", (REQUEST,)).fetchone()


def proven_before_create(prior):
    if not prior or any(prior.get(k) != v for k, v in EXPECTED.items()):
        return False
    row = _receipt()
    return bool(row and hashlib.sha256(row[0].encode()).hexdigest() == COMMAND_HASH
                and hashlib.sha256(row[1]).hexdigest() == OUTPUT_HASH)


def claim_once(ledger, prior):
    """Persist before dispatch. A lost create response must never be replayed."""
    require(proven_before_create(prior), "precreate_receipt_unverified")
    with ledger.db:
        ledger.db.execute("CREATE TABLE IF NOT EXISTS external_create_recovery "
                          "(candidate_id TEXT PRIMARY KEY, request_id TEXT UNIQUE NOT NULL)")
        changed = ledger.db.execute("INSERT OR IGNORE INTO external_create_recovery VALUES (?,?)",
                                    (prior["candidate_id"], REQUEST)).rowcount
        require(changed == 1, "precreate_recovery_already_claimed")
