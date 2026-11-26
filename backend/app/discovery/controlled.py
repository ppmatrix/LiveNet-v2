"""Discovery adapter selected explicitly for the shared PostgreSQL controller."""
import errno
import hashlib
import json
import re
import select
import socket
from threading import Lock, RLock
from uuid import UUID, uuid4

from .worker import Worker
from .journal import JournalError
from .models import Job
from .network import classify_error
from app.network_control.controller import Controller, Endpoint, Blocked


class DiscoverySocket:
    """Exactly one non-blocking connect, absolute deadline and cooperative cancel.

    Construction does not open a descriptor. The controller owns this wrapper
    until close() physically closes its sole raw socket. No detached callbacks.
    """
    def __init__(self, cancelled, deadline, *, socket_factory=None, select_ready=None):
        self.cancelled, self.job_deadline = cancelled, deadline
        self.factory = socket_factory or socket.socket
        self.select_ready = select_ready or select.select
        self.raw = None
        self.closed = False
        self.used = False
        self.value = None

    def connect(self, context):
        if self.used or self.closed:
            raise Blocked('DISCOVERY_SOCKET_SPENT')
        self.used = True
        deadline = min(context.deadline, self.job_deadline)
        def ready():
            if context.cancelled.is_set() or self.cancelled():return 'cancelled'
            if context.clock.monotonic() >= deadline:return 'timeout'
            return None
        stop = ready()
        if stop:return self._stop(stop)
        try:
            self.raw = self.factory(socket.AF_INET, socket.SOCK_STREAM)
            self.raw.setblocking(False)
            stop = ready()
            if stop:return self._stop(stop)
            number = self.raw.connect_ex((context.endpoint.ipv4, context.endpoint.port))
            pending = {errno.EINPROGRESS, errno.EWOULDBLOCK, errno.EALREADY, errno.EINTR}
            while number in pending:
                stop = ready()
                if stop:return self._stop(stop)
                _, writable, exceptional = self.select_ready([], [self.raw], [self.raw],
                                    min(.05, max(0, deadline-context.clock.monotonic())))
                if writable or exceptional:
                    number = self.raw.getsockopt(socket.SOL_SOCKET, socket.SO_ERROR)
            self.value = dict(result='connected') if number == 0 else classify_error(number)
        except (TimeoutError, socket.timeout):
            self.value = dict(result='timeout',code='SOCKET_TIMEOUT')
        except OSError as error:
            self.value = classify_error(error.errno)
        stop = ready()
        if stop:return self._stop(stop)
        return self.value['result']

    def _stop(self, code):
        self.value = dict(result=code,code='SOCKET_TIMEOUT' if code=='timeout' else 'CANCELLED')
        return code

    def close(self):
        if self.closed:return
        if self.raw is not None:self.raw.close()
        self.closed = True


class _AttemptAuthority:
    """Bound to the original durable C-E attempt; not constructible from DB rows."""
    def __init__(self, coordinator, job, endpoint, cancelled, guard):
        self.coordinator, self.job, self.endpoint = coordinator, job, endpoint
        self.attempt = coordinator.active_attempt
        self.cancelled, self.guard = cancelled, guard
        self.used = False
        self.lock = Lock()

    def consume(self, operation, endpoint):
        with self.lock:
            if self.used:return False
            self.used = True
            self.guard()
            return (endpoint == self.endpoint and self.attempt is not None
                    and self.coordinator.active_attempt is self.attempt
                    and not self.cancelled() and self.coordinator.network_allowed(self.job))


class ControlledProbe:
    """One common reservation per TCP port, C-E authority in addition to it."""
    def __init__(self, repository, coordinator, controller, guard, *, socket_factory=None, select_ready=None):
        self.repository, self.coordinator = repository, coordinator
        self.controller, self.guard = controller, guard
        self.socket_factory, self.select_ready = socket_factory, select_ready

    def __call__(self, ip, policy, cancelled=lambda:False, *, deadline=None):
        try:
            namespace = policy.network_namespace
            if not isinstance(namespace,str) or not re.fullmatch(r'[a-z0-9][a-z0-9._:-]{0,254}',namespace):
                raise JournalError('network_namespace_required')
            if self.controller is None or deadline is None:
                raise JournalError('network_control_unavailable')
            record = self.coordinator.active_attempt
            if record is None:raise JournalError('network_authorization_missing')
            job_id = UUID(record['job_id'])
            if not self.coordinator.network_allowed(job_id):raise JournalError('network_authorization_missing')
            with self.repository.transaction() as session:
                job = session.get(Job,job_id)
                if (job is None or job.status!='running'
                        or self.coordinator.policy.for_job(job.policy).snapshot()!=policy.snapshot()
                        or hashlib.sha256(json.dumps(job.policy,sort_keys=True).encode()).hexdigest()!=record['policy_sha256']
                        or ip not in policy.targets(job.target)):
                    raise JournalError('network_authorization_missing')
            evidence = []
            for port in policy.ports:
                if cancelled() or self.controller.clock.monotonic() >= deadline:break
                self.guard()
                endpoint = Endpoint(namespace,ip,port)
                authority = _AttemptAuthority(self.coordinator,job_id,endpoint,cancelled,self.guard)
                permit = self.controller.reserve_discovery(job_id,endpoint,authority,
                                          timeout_ms=max(1,int(policy.target_timeout*1000)))
                if permit is None:
                    # A refused reservation is local contention, not a TCP response.
                    evidence.append(dict(port=port,result='local_error',code='NETWORK_CAPACITY_UNAVAILABLE'))
                    continue
                handle = DiscoverySocket(cancelled,deadline,socket_factory=self.socket_factory,
                                         select_ready=self.select_ready)
                result = self.controller.execute(permit,lambda:handle)
                if result=='cancelled':return None
                if handle.value is None:raise JournalError('network_result_uncertain')
                evidence.append(dict(port=port,**handle.value))
            if cancelled():return None
            if not evidence:return None  # Deadline/cancellation is not positive or negative evidence.
            results = {v['result'] for v in evidence}
            outcome = ('responded' if results & {'connected','refused'} else
                       'error' if results & {'error','local_error','unreachable'} else 'no_response')
            return dict(outcome=outcome,evidence=dict(method='tcp_connect',ports=evidence))
        except BaseException as error:
            if self.controller is not None:self.controller.fence()
            self.coordinator.block(str(error) if isinstance(error,JournalError) else 'network_control_uncertain')
            raise


class ControlledWorker(Worker):
    """Separate opt-in worker. Existing routes continue constructing Worker.

    controller_factory runs on the elected session after C-E initialization; it
    must register a NEW common instance on that session and return its controller.
    Never use this class against DEV without the separately approved cutover.
    """
    def __init__(self, repository, policy, leader_factory, *, coordinator,
                 controller_factory, socket_factory=None, select_ready=None):
        super().__init__(repository,policy,leader_factory,coordinator=coordinator)
        self.common_transport = True
        self._guard_lock = RLock()
        self.controller_factory = controller_factory
        self.network_controller = None
        self.socket_factory, self.select_ready = socket_factory, select_ready
        self.probe = self._not_ready

    def _not_ready(self,*args,**kwargs):
        self.coordinator.block('network_control_unavailable')
        raise JournalError('network_control_unavailable')

    def acquire(self):
        with self.coordinator.lock:
            self._acquire_controlled()

    def _acquire_controlled(self):
        try:
            namespace = self.policy.network_namespace
            if not isinstance(namespace,str) or not re.fullmatch(r'[a-z0-9][a-z0-9._:-]{0,254}',namespace):
                raise JournalError('network_namespace_required')
            if self.controller_factory is None:raise JournalError('network_control_unavailable')
            super().acquire()
            self.network_controller = self.controller_factory(self.leader_connection)
            if not isinstance(self.network_controller,Controller):raise JournalError('network_control_unavailable')
            self.probe = ControlledProbe(self.repository,self.coordinator,self.network_controller,self.guard,
                                        socket_factory=self.socket_factory,select_ready=self.select_ready)
        except BaseException as error:
            self.coordinator.block(str(error) if isinstance(error,JournalError) else 'network_control_uncertain')
            raise

    def guard(self):
        with self._guard_lock:
            return self._guard_controlled()

    def _guard_controlled(self):
        try:
            lease = super().guard()
            if self.network_controller is not None:self.network_controller.guard()
            return lease
        except BaseException:
            if self.network_controller is not None:self.network_controller.fence()
            self.coordinator.block('leadership_lost')
            raise

    def close(self):
        if self.network_controller is not None:self.network_controller.fence()
        super().close()


def register_discovery_controller(connection, store, host_id, journal_identity, *, clock=None):
    """Explicit opt-in factory helper; never reads config or acquires leadership.

    Caller already holds C-E leadership on this session, with a durable Journal.
    host_id is separately pinned administrative identity, not inferred from CIDR.
    """
    from sqlalchemy import text
    from app.network_control.store import CommitUncertain
    identifier = uuid4()
    params = dict(id=identifier,host=host_id,boot=UUID(journal_identity['boot_id']),
                  pid=journal_identity['pid'],ticks=int(journal_identity['start_ticks']))
    connection.execute(text("SELECT set_config('statement_timeout',:s,true),set_config('lock_timeout',:l,true)"),
                       dict(s=str(store.statement_ms),l=str(store.lock_ms)))
    backend = connection.execute(text('SELECT pg_backend_pid()')).scalar_one()
    epoch = connection.execute(text("SELECT network_control.register_instance(:id,'discovery',:host,:boot,:pid,:ticks)"),params).scalar_one()
    try:connection.commit()
    except BaseException as error:raise CommitUncertain('register',backend) from error
    receipt = store.instance(identifier)
    if (receipt['id']!=str(identifier) or receipt['epoch']!=epoch or receipt['backend_pid']!=backend
            or receipt['host_id']!=str(host_id) or receipt['boot_id']!=str(params['boot'])
            or receipt['os_pid']!=params['pid'] or receipt['start_ticks']!=params['ticks']):
        raise Blocked('DISCOVERY_REGISTRATION_UNCONFIRMED')
    return Controller(store,identifier,epoch,clock=clock)
