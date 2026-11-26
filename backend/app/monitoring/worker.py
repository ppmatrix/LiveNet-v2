"""Explicit process scheduler. No application, pool, connection or timer on import."""
from concurrent.futures import ThreadPoolExecutor, wait
from datetime import datetime
from pathlib import Path
from threading import Event
from uuid import UUID, uuid4
import os

from sqlalchemy import text

from app.network_control.controller import Controller, Clock, Blocked
from app.network_control.store import CommitUncertain
from .tcp import MonitoringSocket

LEADER_KEY = 701030114


def process_identity():
    pid = os.getpid()
    return dict(pid=pid,boot_id=UUID(Path('/proc/sys/kernel/random/boot_id').read_text().strip()),
                start_ticks=int(Path(f'/proc/{pid}/stat').read_text().rsplit(') ',1)[1].split()[19]))


class Executor:
    """Only accepts an opaque permit; result reduction stays transactional in SQL."""
    def __init__(self, controller, *, socket_factory=None, select_ready=None):
        self.controller = controller
        self.socket_factory, self.select_ready = socket_factory, select_ready

    def execute(self, permit):
        result = self.controller.execute(permit,lambda:MonitoringSocket(
            socket_factory=self.socket_factory,select_ready=self.select_ready))
        if result == 'clock_uncertain':raise Blocked('MON_CLOCK_UNCERTAIN')
        return result


class Scheduler:
    """One elected process, at most ten local tasks, no queued interval backlog.

    start() elects/validates but never claims. tick() selects due checks from server
    UTC, and pool work is bounded by free local slots. No resume/import from runs.
    """
    def __init__(self, store, host_id, *, clock=None, identity_factory=process_identity,
                 socket_factory=None, select_ready=None, poll_seconds=.25, prepare_leader=None):
        if not .05 <= poll_seconds <= 1:raise ValueError('MON_INVALID_POLL')
        self.store, self.host_id = store, UUID(str(host_id))
        self.clock = clock or Clock()
        self.identity_factory = identity_factory
        self.socket_factory, self.select_ready = socket_factory, select_ready
        self.poll_seconds = poll_seconds
        self.prepare_leader = prepare_leader
        self.state, self.reason = 'STARTING', None
        self.stop = Event()
        self._signal_stop = False
        self.instance, self.epoch = uuid4(), None
        self.leader = self.controller = self.executor = self.pool = None
        self.futures = set()
        self.last_utc = self.last_monotonic = None
        self.closed = False

    def block(self, reason):
        self.state, self.reason = 'BLOCKED', reason
        self.stop.set()
        if self.controller is not None:self.controller.fence()

    def _leader_guard(self):
        if self.leader is None:raise Blocked('MON_NO_LEADER')
        try:
            held = self.leader.execute(text("SELECT EXISTS(SELECT FROM pg_locks WHERE locktype='advisory' AND granted AND pid=pg_backend_pid() AND classid::bigint=0 AND objid=:k AND objsubid=1)"),dict(k=LEADER_KEY)).scalar_one()
            self.leader.rollback()
            if not held:raise Blocked('MON_LEADERSHIP_LOST')
            if self.controller is not None:self.controller.guard()
        except BaseException:
            self.block('leadership_uncertain')
            raise

    def _observe(self):
        self._leader_guard()
        snapshot = self.store.scheduler_snapshot(self.instance)
        utc = datetime.fromisoformat(snapshot['observed_at'])
        mono = self.clock.monotonic()
        if (utc.tzinfo is None or (self.last_utc is not None and utc < self.last_utc)
                or (self.last_monotonic is not None and mono < self.last_monotonic)):
            raise Blocked('MON_CLOCK_UNCERTAIN')
        self.last_utc, self.last_monotonic = utc, mono
        return snapshot

    def start(self):
        if self.leader is not None or self.closed or self.state != 'STARTING':
            raise Blocked('MON_INSTANCE_NOT_NEW')
        try:
            self.leader = self.store.connect()
            self.store._require_transactional(self.leader)
            self.leader.execute(text("SELECT set_config('statement_timeout',:s,false),set_config('lock_timeout',:l,false),set_config('idle_in_transaction_session_timeout',:s,false)"),
                                dict(s=str(self.store.statement_ms),l=str(self.store.lock_ms)))
            held = self.leader.execute(text('SELECT pg_try_advisory_lock(:k)'),dict(k=LEADER_KEY)).scalar_one()
            if not held:raise Blocked('MON_LEADER_EXISTS')
            if self.prepare_leader is not None:
                self.prepare_leader(self.leader)
            self.leader.commit()
            identity = self.identity_factory()
            backend = self.leader.execute(text('SELECT pg_backend_pid()')).scalar_one()
            self.epoch = self.leader.execute(text("SELECT network_control.register_instance(:id,'monitoring',:host,:boot,:pid,:ticks)"),
                dict(id=self.instance,host=self.host_id,boot=identity['boot_id'],pid=identity['pid'],ticks=identity['start_ticks'])).scalar_one()
            try:self.leader.commit()
            except BaseException as error:raise CommitUncertain('register',backend) from error
            receipt = self.store.instance(self.instance)
            if (receipt['epoch']!=self.epoch or receipt['id']!=str(self.instance)
                    or receipt['backend_pid']!=backend or receipt['host_id']!=str(self.host_id)
                    or receipt['boot_id']!=str(identity['boot_id']) or receipt['os_pid']!=identity['pid']
                    or receipt['start_ticks']!=identity['start_ticks']):
                raise Blocked('MON_REGISTRATION_UNCONFIRMED')
            self.controller = Controller(self.store,self.instance,self.epoch,clock=self.clock)
            self.executor = Executor(self.controller,socket_factory=self.socket_factory,select_ready=self.select_ready)
            self._observe()
            self.pool = ThreadPoolExecutor(max_workers=10,thread_name_prefix='monitoring')
            self.state = 'READY'
        except BaseException:
            self.block('startup_uncertain')
            raise

    def tick(self):
        if self.state!='READY' or self.stop.is_set():raise Blocked('MON_NOT_READY')
        try:
            for future in tuple(self.futures):
                if future.done():
                    future.result()
                    self.futures.remove(future)
            snapshot = self._observe()
            admitted = 0
            for value in snapshot['checks'][:10-len(self.futures)]:
                if self.stop.is_set() or self._signal_stop:break
                self._leader_guard()
                permit = self.controller.claim_monitoring(UUID(value))
                if permit is not None:
                    if self.stop.is_set() or self._signal_stop:
                        self.request_stop()
                        break
                    self.futures.add(self.pool.submit(self.executor.execute,permit))
                    admitted += 1
            return admitted
        except BaseException:
            self.block('execution_or_persistence_uncertain')
            raise

    def signal_stop(self):
        # Python signal handlers can interrupt code holding controller/Event
        # locks. Only assign a flag here; the main loop performs fencing/drain.
        self._signal_stop = True

    def request_stop(self):
        self.stop.set()
        if self.controller is not None:self.controller.fence()

    def close(self, *, timeout=30):
        """Bounded cooperative drain. Unknown proof/COMMIT keeps durable evidence.

        No timeout ever frees a reservation or kills another owner. Adapters must
        obey cancellation and SQL/connect budgets; uncooperative code is BLOCKED.
        """
        if self.closed:return self.state=='STOPPED'
        was_blocked = self.state=='BLOCKED'
        self.request_stop()
        clean = not was_blocked
        done,pending = wait(tuple(self.futures),timeout=max(0,timeout))
        if pending:clean=False
        for future in done:
            error = future.exception() if not future.cancelled() else None
            if error is not None and not (isinstance(error,Blocked) and str(error) in {
                    'NETWORK_CANCELLED','NETWORK_PERMISSION_SPENT_OR_CANCELLED','NETWORK_CONTROLLER_FENCED'}):
                clean=False
        if self.pool is not None:self.pool.shutdown(wait=False,cancel_futures=True)
        if clean and self.controller is not None:
            try:
                for operation in self.controller.pending_operations():
                    self.controller.settle(operation)
                self.store.write('retire',instance=self.instance)
                if not self.store.retired(self.instance):raise Blocked('MON_RETIREMENT_UNCONFIRMED')
            except BaseException:clean=False
        if self.leader is not None:
            self.leader.close()
            self.leader=None
        self.closed=True
        if clean and self.controller is not None:self.state,self.reason='STOPPED',None
        else:self.state,self.reason='BLOCKED',self.reason or 'shutdown_uncertain'
        return self.state=='STOPPED'

    def run(self):
        try:
            self.start()
            while not self.stop.is_set() and not self._signal_stop:
                self.tick()
                self.stop.wait(self.poll_seconds)
        finally:
            self.close()
        return 0 if self.state=='STOPPED' else 78
