"""Private purpose-specific execution adapter. No public ingress yet.

The authenticated gateway/bridge must supply a verified probe principal, not
an arbitrary principal string from an RPC. Uses the pinned SSH transport and
real node worker, and a durable claim before any dispatch. No replay on crash.
"""
import re
import sqlite3
import time
from .gateway_request_ownership import ensure_probe_table, is_scoped_periodic_id, owner_kind
from .mcp_health_probe_contract import NODE, validate_call
from .watchtower_exec_transport import pinned_transport, SSHTransportFailure

FAILURE_STAGES = frozenset(('ssh_transport','worker_readiness','ssh_timeout','remote_rejected','receipt_missing','executor_busy'))

TERMINAL = frozenset(('succeeded','failed','cancelled','timed_out','unknown'))
PROBE_WINDOW_SECONDS = 1800


def missing_receipt(value, rid):
    return (type(value) is dict and type(value.get('schema')) is int
            and value.get('nonce_match') is False and value == {
                'schema': 1, 'node': NODE, 'request_id': rid,
                'status': 'missing', 'nonce_match': False,
            })

class ProbeExecution:
    def __init__(self, execution, *, clock=time.time):
        self.execution=execution
        self.ledger=execution.ledger
        self.clock=clock

    def _check(self, principal, *, eligibility=True):
        if type(principal) is not str or not re.fullmatch('[0-9a-f]{24}',principal):
            raise PermissionError('invalid_probe_principal')
        self.execution._allow(principal)
        if eligibility:
            self.execution._current_eligibility(NODE)
        return pinned_transport(self.execution.relay.transport,NODE).node.host_key_sha256

    @staticmethod
    def _schema(db):
        ensure_probe_table(db)

    def start(self, principal, args):
        rid=validate_call('node_exec',args)
        host=self._check(principal)
        now=int(self.clock())
        with self.ledger.connection() as db:
            self._schema(db)
            db.execute('BEGIN IMMEDIATE')
            old=db.execute('SELECT * FROM health_probe_requests WHERE request_id=?',(rid,)).fetchone()
            if old:
                if old['principal']!=principal or old['host_key']!=host:
                    raise PermissionError('probe_receipt_denied')
                return self._projection(old)
            if db.execute("SELECT 1 FROM request_admission_gate").fetchone():
                raise sqlite3.IntegrityError("gateway health admission closed")
            if owner_kind(db, rid) is not None or is_scoped_periodic_id(db, rid):
                raise PermissionError('request_id_conflict')
            if db.execute('SELECT COUNT(*) FROM health_probe_requests').fetchone()[0]>=100000:
                raise RuntimeError('probe_ledger_full')
            if db.execute('SELECT 1 FROM health_probe_requests WHERE principal=? AND status NOT IN (?,?,?,?,?)',(principal,*sorted(TERMINAL))).fetchone():
                raise PermissionError('probe_in_flight')
            if db.execute('SELECT COUNT(*) FROM health_probe_requests WHERE principal=? AND created>=?',(principal,now-PROBE_WINDOW_SECONDS)).fetchone()[0]>=3:
                raise PermissionError('probe_rate_limit')
            db.execute('INSERT INTO health_probe_requests(request_id,principal,host_key,created,status) VALUES (?,?,?,?,?)',(rid,principal,host,now,'uncertain'))
        # Claim is committed. Exceptions leave uncertain; never resubmit.
        try:
            response=self.execution.relay.transport.invoke({'operation':'health_probe_submit','node':NODE,'request_id':rid})
        except SSHTransportFailure as exc:
            self._failure(rid,exc.stage)
            return {'schema':1,'node':NODE,'request_id':rid,'status':'uncertain','nonce_match':False}
        if type(response) is not dict or response.get('node')!=NODE or response.get('request_id')!=rid:
            raise PermissionError('probe_receipt_mismatch')
        if response == {'node': NODE, 'request_id': rid, 'status': 'busy'}:
            with self.ledger.connection() as db:
                db.execute('BEGIN IMMEDIATE')
                db.execute("UPDATE health_probe_requests SET status='failed', failure_stage='executor_busy' "
                           "WHERE request_id=? AND status='uncertain'", (rid,))
                row = db.execute('SELECT * FROM health_probe_requests WHERE request_id=?', (rid,)).fetchone()
                return self._projection(row)
        if response.get('status')=='rejected' and response.get('failure_stage')=='worker_readiness':
            self._failure(rid,'worker_readiness')
        if response.get('status')=='accepted':
            with self.ledger.connection() as db:
                db.execute("UPDATE health_probe_requests SET status='dispatched' WHERE request_id=? AND status='uncertain'",(rid,))
        return {'schema':1,'node':NODE,'request_id':rid,'status':'dispatched' if response.get('status')=='accepted' else 'uncertain','nonce_match':False}

    @staticmethod
    def _projection(row):
        return {'schema':1,'node':NODE,'request_id':row['request_id'],'status':row['status'],'nonce_match':bool(row['nonce_match'])}

    def result(self, principal, args):
        rid=validate_call('node_result',args)
        host=self._check(principal,eligibility=False)
        with self.ledger.connection() as db:
            self._schema(db)
            row=db.execute('SELECT * FROM health_probe_requests WHERE request_id=?',(rid,)).fetchone()
            if not row or row['principal']!=principal or row['host_key']!=host:
                raise PermissionError('probe_receipt_denied')
            if row['status'] in TERMINAL:
                return self._projection(row)
        try:
            value=self.execution.relay.transport.invoke({'operation':'health_probe_result','node':NODE,'request_id':rid})
        except SSHTransportFailure as exc:
            self._failure(rid,exc.stage)
            return self._projection(row)
        if missing_receipt(value, rid):
            self._failure(rid,'receipt_missing')
            # Keep the durable claim nonterminal. No submit or synthetic success.
            return self._projection(row)
        if (type(value) is not dict or set(value)!={'schema','node','request_id','status','nonce_match'} or value['schema']!=1
                or value['node']!=NODE or value['request_id']!=rid or type(value['nonce_match']) is not bool
                or value['status'] not in TERMINAL|{'queued','running'} or (value['nonce_match'] and value['status']!='succeeded')):
            raise PermissionError('invalid_probe_receipt')
        if value['status'] in TERMINAL:
            with self.ledger.connection() as db:
                db.execute('BEGIN IMMEDIATE')
                row=db.execute('SELECT * FROM health_probe_requests WHERE request_id=?',(rid,)).fetchone()
                if row['status'] in TERMINAL:
                    if self._projection(row)!=value: raise PermissionError('conflicting_probe_receipt')
                else:
                    db.execute('UPDATE health_probe_requests SET status=?,nonce_match=? WHERE request_id=?',(value['status'],int(value['nonce_match']),rid))
        return value

    def retire_missing(self, principal, rid):
        """Operator recovery only. A missing receipt never proves non-execution."""
        rid = validate_call('node_result', {'request_id': rid})
        host = self._check(principal)
        cutoff = int(self.clock()) - PROBE_WINDOW_SECONDS
        query = ('SELECT created, status, failure_stage, nonce_match FROM health_probe_requests '
                 'WHERE request_id=? AND principal=? AND host_key=?')
        binding = (rid, principal, host)
        with self.ledger.read_connection() as db:
            row = db.execute(query, binding).fetchone()
            if (row is None or row['created'] >= cutoff
                    or row['status'] not in ('uncertain', 'dispatched')
                    or row['failure_stage'] not in ('receipt_missing', 'remote_rejected')
                    or row['nonce_match'] != 0):
                raise PermissionError('probe claim is not eligible for retirement')
            original = tuple(row)

        receipt = self.execution.relay.transport.invoke(
            {'operation': 'health_probe_result', 'node': NODE, 'request_id': rid},
        )
        if not missing_receipt(receipt, rid) or self._check(principal) != host:
            raise PermissionError('exact missing receipt could not be verified')

        with self.ledger.connection() as db:
            db.execute('BEGIN IMMEDIATE')
            if db.execute('SELECT 1 FROM request_admission_gate').fetchone() is not None:
                raise PermissionError('gateway admission is fenced')
            row = db.execute(query, binding).fetchone()
            if row is None or tuple(row) != original:
                raise PermissionError('probe claim changed during retirement')
            db.execute('''CREATE TABLE IF NOT EXISTS health_probe_retirements (
                request_id TEXT PRIMARY KEY, retired_at INTEGER NOT NULL,
                previous_status TEXT NOT NULL, failure_stage TEXT NOT NULL)''')
            db.execute('INSERT INTO health_probe_retirements VALUES (?,?,?,?)',
                       (rid, int(self.clock()), row['status'], row['failure_stage']))
            db.execute("UPDATE health_probe_requests SET status='unknown' WHERE request_id=?", (rid,))
        return {'status': 'unknown', 'evidence': 'receipt_missing'}


    def _failure(self, rid, stage):
        if stage not in FAILURE_STAGES:
            raise ValueError('invalid_probe_failure_stage')
        with self.ledger.connection() as db:
            db.execute('UPDATE health_probe_requests SET failure_stage=? WHERE request_id=? AND failure_stage IS NULL',(stage,rid))

    def diagnostic(self, principal, args):
        rid=validate_call('node_exec_diagnostic',args)
        host=self._check(principal,eligibility=False)
        with self.ledger.connection() as db:
            self._schema(db)
            row=db.execute('SELECT * FROM health_probe_requests WHERE request_id=?',(rid,)).fetchone()
            if not row or row['principal']!=principal or row['host_key']!=host:
                raise PermissionError('probe_receipt_denied')
            if row['failure_stage'] in FAILURE_STAGES:
                return {'request_id':rid,'status':'failure','stage':row['failure_stage']}
        return {'request_id':rid,'status':'unknown'}
