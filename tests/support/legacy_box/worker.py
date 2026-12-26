"""Old client API for disposable compatibility cases only."""
from gway_remote.node_exec_worker import Jobs as Executor, validate_request_id


class Jobs(Executor):
    def maintenance_gate_idle(self, token):
        """Recheck the exact owned gate and known ledger idleness together."""
        validate_request_id(token)
        with self.connection() as db:
            db.execute("BEGIN")
            row = db.execute("SELECT token FROM job_admission_gate").fetchone()
            return row is not None and row["token"] == token and self._executor_idle(db)

    def try_freeze_idle_for_maintenance(self, token):
        """Acquire the existing local admission gate only when the ledger is idle.

        This is the executor-side primitive, not node-wide backup authority.
        Never take over an existing freeze (even with a repeated token),
        cancel jobs, discard cleanup evidence or automatically release a gate.
        """
        validate_request_id(token)
        with self.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            if db.execute("SELECT 1 FROM job_admission_gate").fetchone():
                return False
            # Unknown receipts require independent live drain evidence.
            if not self._executor_idle(db):
                return False
            db.execute("INSERT INTO job_admission_gate VALUES (1,?)", (token,))
            return True
