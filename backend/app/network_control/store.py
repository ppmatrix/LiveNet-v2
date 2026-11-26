"""Short PostgreSQL transactions; no connection to an installation at import time."""
from contextlib import contextmanager
from typing import Callable
from uuid import UUID
import json

from sqlalchemy import text
from sqlalchemy.engine import Connection


class CommitUncertain(RuntimeError):
    """Never retry T1/T2 or publish a right in response to this exception."""

    def __init__(self, phase: str, backend_pid=None):
        super().__init__('NETWORK_COMMIT_UNCERTAIN:' + phase)
        self.phase = phase
        self.backend_pid = backend_pid


class PostgresStore:
    """Caller supplies fresh, identity-pinned connections for ONE database/role.

    A factory must not return the leader session or a shared transaction. Credentials
    and installation selection belong to the future adapters. SQL errors are not
    logged here. Statement/lock budgets apply to every transaction.
    """

    _sql = {
        'T1': 'SELECT monitoring.claim_occurrence(:run,:op,:instance,:check)',
        'reserve': 'SELECT network_control.reserve_operation(:op,:instance,:namespace,CAST(:ip AS inet),:port,:job,NULL,NULL)',
        'T2': 'SELECT network_control.start_operation(:op,:instance)',
        'T3': 'SELECT monitoring.complete_run(:run,:op,:instance,:result,:code,:completed,:duration)',
        'close': 'SELECT network_control.close_operation(:op,:instance,:proof)',
        'retire': 'SELECT network_control.retire_instance(:instance)',
        'uncertain': 'SELECT network_control.mark_uncertain(:op,:instance)',
        'C1': 'SELECT network_control.begin_identifier_close(:identifier,:actor,:version,:intent)',
        'C2': 'SELECT network_control.finish_identifier_close(:identifier,:actor,:version,:intent)',
        'recover': 'SELECT network_control.recover_abandoned(:plan,:instance,CAST(:proof AS jsonb))',
    }

    def __init__(self, connect: Callable[[], Connection], *, statement_ms=5000, lock_ms=1000):
        if not 0 < lock_ms <= statement_ms <= 30000:
            raise ValueError('NETWORK_INVALID_SQL_BUDGET')
        self.connect = connect
        self.statement_ms, self.lock_ms = statement_ms, lock_ms

    @staticmethod
    def _require_transactional(c):
        if (c.dialect.name != 'postgresql'
                or getattr(c.connection.driver_connection, 'autocommit', True)):
            raise ValueError('NETWORK_TRANSACTIONAL_CONNECTION_REQUIRED')

    @contextmanager
    def _transaction(self, readonly=False):
        with self.connect() as c:
            self._require_transactional(c)
            with c.begin():
                if readonly:
                    c.execute(text('SET TRANSACTION READ ONLY'))
                c.execute(text("SELECT set_config('statement_timeout',:s,true),set_config('lock_timeout',:l,true),set_config('idle_in_transaction_session_timeout',:s,true)"),
                          dict(s=str(self.statement_ms), l=str(self.lock_ms)))
                yield c

    def write(self, phase, *, publish_admission=None, **params):
        return self._write(phase, self._sql[phase], publish_admission=publish_admission, **params)

    def _write(self, phase, statement, *, publish_admission=None, **params):
        # This explicit commit boundary also permits injection of a lost COMMIT
        # response without substituting mocks for PostgreSQL integrity tests.
        with self.connect() as c:
            self._require_transactional(c)
            tx = c.begin()
            try:
                c.execute(text("SELECT set_config('statement_timeout',:s,true),set_config('lock_timeout',:l,true),set_config('idle_in_transaction_session_timeout',:s,true)"),
                          dict(s=str(self.statement_ms), l=str(self.lock_ms)))
                backend_pid = c.execute(text('SELECT pg_backend_pid()')).scalar_one()
                result = c.execute(text(statement), params).scalar_one()
            except BaseException:
                tx.rollback()
                raise
            try:
                tx.commit()
            except BaseException as exc:
                # Even a transport error after a successful server COMMIT is
                # uncertain. The caller must not infer a new right from SELECT.
                raise CommitUncertain(phase, backend_pid) from exc
            return publish_admission(result, None) if publish_admission is not None else result

    def scheduler_snapshot(self, instance):
        with self._transaction(readonly=True) as c:
            return c.execute(text('SELECT monitoring.scheduler_snapshot(:instance)'),
                             dict(instance=instance)).scalar_one()

    def retired(self, instance):
        with self._transaction(readonly=True) as c:
            return c.execute(text('SELECT network_control.confirm_retired(:instance)'),
                             dict(instance=instance)).scalar_one()

    def instance(self, instance):
        with self._transaction(readonly=True) as c:
            return c.execute(text('SELECT network_control.inspect_instance(:instance)'),
                             dict(instance=instance)).scalar_one()

    def operation(self, op: UUID, instance: UUID):
        with self._transaction(readonly=True) as c:
            return c.execute(text('SELECT network_control.inspect_operation(:op,:instance)'),
                             dict(op=op, instance=instance)).scalar_one()

    def transaction_gone(self, backend_pid):
        # Absence of a row is not rollback proof while the original session can
        # still COMMIT. PID reuse conservatively blocks instead of guessing.
        if backend_pid is None:
            return False
        with self._transaction(readonly=True) as c:
            return c.execute(text('SELECT NOT EXISTS(SELECT FROM pg_stat_activity WHERE pid=:pid)'),
                             dict(pid=backend_pid)).scalar_one()

    def identifier(self, identifier, actor):
        with self._transaction(readonly=True) as c:
            return c.execute(text('SELECT network_control.inspect_identifier(:identifier,:actor)'),
                             dict(identifier=identifier, actor=actor)).scalar_one()

    def recover(self, plan, identity, verifier):
        proof = verifier.prove_dead(identity)
        if proof is None:
            raise RuntimeError('NETWORK_PHYSICAL_IDENTITY_UNPROVEN')
        result = self.write('recover', plan=plan, instance=identity.instance_id, proof=json.dumps(proof))
        with self._transaction(readonly=True) as c:
            receipt = c.execute(text('SELECT network_control.inspect_recovery(:plan)'), dict(plan=plan)).scalar_one()
        if not receipt or receipt['instance_id'] != str(identity.instance_id) or receipt['proof'] != proof:
            raise RuntimeError('NETWORK_RECOVERY_CONFIRMATION_FAILED')
        return result
