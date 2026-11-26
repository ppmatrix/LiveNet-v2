"""Common admission protocol, deliberately without a socket implementation.

Only trusted future adapters may supply socket/Discovery-authority implementations.
Importing this library creates no connections, worker, timer, or network activity.
"""
from dataclasses import dataclass, field
from datetime import datetime, timezone
from threading import Event, Lock
from time import monotonic
from typing import Protocol, Callable
from uuid import UUID, uuid4
import os

from .store import CommitUncertain


class Blocked(RuntimeError):
    pass


class Clock:
    monotonic = staticmethod(monotonic)

    @staticmethod
    def utcnow():
        return datetime.now(timezone.utc)


@dataclass(frozen=True)
class Endpoint:
    namespace: str
    ipv4: str
    port: int


@dataclass(frozen=True)
class RunContext:
    endpoint: Endpoint
    deadline: float
    cancelled: Event
    clock: Clock

    def checkpoint(self):
        if self.cancelled.is_set():
            raise Blocked('NETWORK_CANCELLED')
        if self.clock.monotonic() >= self.deadline:
            raise TimeoutError('NETWORK_DEADLINE')


class OwnedSocket(Protocol):
    """Trusted adapter owns ALL callbacks/handles, obeys absolute deadline/event.

    close() must quiesce every callback and permanently revoke connect capability.
    closed is a physical assertion, not a request to close. No detached work may
    retain a handle after it becomes true. Constructors must perform no connect.
    """
    @property
    def closed(self) -> bool: ...
    def connect(self, context: RunContext) -> str: ...
    def close(self) -> None: ...


class DiscoveryAuthority(Protocol):
    """Future C-E adapter: consumes the original journalled, single-use right.

    PostgreSQL running-job status alone must never implement this interface.
    Failure, uncertainty or process restart must return false, not rebuild a right.
    """
    def consume(self, operation: UUID, endpoint: Endpoint) -> bool: ...


class Permit:
    """Opaque local identity, never a credential transferable across processes."""
    __slots__ = ()

    def __reduce_ex__(self, protocol):
        raise TypeError('NETWORK_PERMIT_NOT_SERIALIZABLE')

    def __copy__(self):
        raise TypeError('NETWORK_PERMIT_NOT_COPYABLE')

    def __deepcopy__(self, memo):
        raise TypeError('NETWORK_PERMIT_NOT_COPYABLE')


@dataclass
class _Entry:
    op: UUID
    run: UUID | None = None
    identifier: UUID | None = None
    authority: DiscoveryAuthority | None = None
    timeout_ms: int = 3000
    gate: Lock = field(default_factory=Lock)
    cancel: Event = field(default_factory=Event)
    permit: Permit | None = None
    binding: dict | None = None
    consumed: bool = False
    factory_entered: bool = False
    socket: OwnedSocket | None = None
    physical_closed: bool = False
    completion: dict | None = None
    resolved: bool = False
    commit_uncertain: bool = False
    uncertain_backend: int | None = None


class Controller:
    """One instance/epoch and one lifetime. Never reconstructs a registry from DB.

    SQL budgets are enforced by PostgresStore. No background polling is created:
    the adapter must call guard() on leadership signals/heartbeats; execute also
    revalidates independently immediately before passing control to the socket.
    """
    def __init__(self, store, instance: UUID, epoch: int, *, clock=None):
        self.store, self.instance, self.epoch = store, instance, epoch
        self.clock = clock or Clock()
        self._entries = {}
        self._permits = {}
        self._lock = Lock()
        self._blocked = Event()
        self._pid = os.getpid()

    def _same_process(self):
        if os.getpid() != self._pid:
            raise Blocked("NETWORK_PROCESS_CHANGED")

    def _retire(self, e):
        e.resolved = True
        with self._lock:
            self._entries.pop(e.op, None)
            if e.permit is not None:
                self._permits.pop(e.permit, None)

    def _new(self, **kw):
        self._same_process()
        if self._blocked.is_set():
            raise Blocked('NETWORK_CONTROLLER_FENCED')
        e = _Entry(uuid4(), **kw)
        with self._lock:
            if self._blocked.is_set():
                raise Blocked('NETWORK_CONTROLLER_FENCED')
            self._entries[e.op] = e
        return e

    @staticmethod
    def _identity(snapshot):
        return {k: snapshot.get(k) for k in ('id', 'instance_id', 'epoch', 'domain',
                'run_id', 'job_id', 'identifier_id', 'namespace', 'target_ipv4',
                'port', 'slot_no', 'revision', 'generation', 'sequence')}

    def _snapshot(self, e, status, *, authority=True):
        s = self.store.operation(e.op, self.instance)
        if (not s or s['instance_id'] != str(self.instance) or s['epoch'] != self.epoch
                or s['status'] != status or (authority and not s['authoritative'])
                or (e.binding is not None and self._identity(s) != e.binding)):
            raise Blocked('NETWORK_CONFIRMATION_FAILED')
        return s

    def _publish(self, e):
        s = self._snapshot(e, 'reserved')
        if self._blocked.is_set() or e.cancel.is_set():
            raise Blocked('NETWORK_CANCELLED')
        e.binding = self._identity(s)
        e.identifier = UUID(s['identifier_id']) if s['identifier_id'] else None
        e.timeout_ms = s['timeout_ms'] or e.timeout_ms
        e.permit = Permit()
        with self._lock:
            self._permits[e.permit] = e
        return e.permit

    def claim_monitoring(self, check: UUID):
        """T1 only; not a scheduler. Caller chooses one authorized due check."""
        e = self._new(run=uuid4())
        with e.gate:
            try:
                r = self.store.write('T1', run=e.run, op=e.op, instance=self.instance, check=check)
                if not r or r['status'] != 'admitted':
                    self._retire(e)
                    return None
                return self._publish(e)
            except BaseException as exc:
                if isinstance(exc, CommitUncertain):
                    e.commit_uncertain = True
                    e.uncertain_backend = exc.backend_pid
                e.cancel.set()
                self.fence()
                raise

    def reserve_discovery(self, job: UUID, endpoint: Endpoint, authority: DiscoveryAuthority, *, timeout_ms=3000):
        """Not wired to Discovery. Requires a live, original C-E authorization."""
        if authority is None or not 1 <= timeout_ms <= 10000:
            raise ValueError('NETWORK_DISCOVERY_AUTHORITY_REQUIRED')
        e = self._new(authority=authority, timeout_ms=timeout_ms)
        with e.gate:
            try:
                slot = self.store.write('reserve', op=e.op, instance=self.instance,
                                        namespace=endpoint.namespace, ip=endpoint.ipv4, port=endpoint.port, job=job)
                if slot is None:
                    self._retire(e)
                    return None
                return self._publish(e)
            except BaseException as exc:
                if isinstance(exc, CommitUncertain):
                    e.commit_uncertain = True
                    e.uncertain_backend = exc.backend_pid
                e.cancel.set()
                self.fence()
                raise

    def _entry(self, permit):
        self._same_process()
        with self._lock:
            e = self._permits.get(permit)
        if e is None:
            raise Blocked('NETWORK_UNKNOWN_PERMIT')
        return e

    def fence(self):
        """Irreversible local fencing. Non-blocking; no premature release."""
        self._blocked.set()
        with self._lock:
            entries = tuple(self._entries.values())
        for e in entries:
            e.cancel.set()

    def guard(self):
        """Cooperative leadership/authorization heartbeat, no capacity release."""
        with self._lock:
            entries = tuple(e for e in self._entries.values() if not e.resolved
                            and (e.permit is not None or e.consumed))
        try:
            for e in entries:
                s = self.store.operation(e.op, self.instance)
                if e.resolved:
                    continue
                if not s or not s['authoritative']:
                    raise Blocked('NETWORK_AUTHORITY_LOST')
        except BaseException:
            self.fence()
            raise

    def execute(self, permit: Permit, factory: Callable[[], OwnedSocket]):
        """Consumes once. A factory must not hide handles if construction fails.

        Unknown factory failure is conservatively uncertain. This method does not
        retry any probe; callers cannot recover a right by repeating execute().
        """
        e = self._entry(permit)
        with e.gate:
            if e.consumed or e.cancel.is_set() or self._blocked.is_set():
                raise Blocked('NETWORK_PERMISSION_SPENT_OR_CANCELLED')
            e.consumed = True
            try:
                self.store.write('T2', op=e.op, instance=self.instance)
                self._snapshot(e, 'in_flight')
                # Separate fresh read immediately before socket handoff.
                s = self._snapshot(e, 'in_flight')
                endpoint = Endpoint(s['namespace'], s['target_ipv4'], s['port'])
                if e.authority is not None and not e.authority.consume(e.op, endpoint):
                    raise Blocked('NETWORK_DISCOVERY_PERMISSION_REFUSED')
                context = RunContext(endpoint, self.clock.monotonic() + e.timeout_ms / 1000,
                                     e.cancel, self.clock)
                context.checkpoint()
                if self._blocked.is_set():
                    raise Blocked('NETWORK_CONTROLLER_FENCED')
                e.factory_entered = True
                e.socket = factory()
                started = self.clock.monotonic()
                try:
                    context.checkpoint()
                    code = e.socket.connect(context)
                    if self.clock.monotonic() >= context.deadline:
                        code = 'timeout'
                finally:
                    e.socket.close()
                    e.physical_closed = e.socket.closed is True
                if not e.physical_closed:
                    raise Blocked('NETWORK_PHYSICAL_CLOSURE_UNPROVEN')
                if code == 'cancelled':
                    self._release(e)
                    return code
                if e.run is not None:
                    e.completion = dict(run=e.run, op=e.op, instance=self.instance, result=uuid4(),
                                        code=code, completed=self.clock.utcnow(),
                                        duration=max(0, int((self.clock.monotonic() - started) * 1000)))
                    return self._complete(e)
                self._release(e)
                return code
            except BaseException:
                # A committed T3 may already have closed the reservation. Do not
                # mutate it back to uncertain or create a replacement operation.
                e.cancel.set()
                self.fence()
                if e.completion is None:
                    self._uncertain(e)
                raise

    def _uncertain(self, e):
        try:
            self.store.write('uncertain', op=e.op, instance=self.instance)
        except Exception:
            # Existing reserved/in_flight rows still occupy capacity. Failure to
            # label uncertain must not authorize local release or a fresh probe.
            self.fence()

    def _complete(self, e):
        value = self.store.write('T3', **e.completion)
        s = self._snapshot(e, 'closed', authority=False)
        if s['result_id'] != str(e.completion['result']):
            raise Blocked('NETWORK_RESULT_CONFIRMATION_FAILED')
        self._retire(e)
        return value

    def _release(self, e):
        if e.factory_entered and not e.physical_closed:
            raise Blocked('NETWORK_PHYSICAL_CLOSURE_UNPROVEN')
        proof = 'socket_closed' if e.factory_entered else 'no_socket_created'
        self.store.write('close', op=e.op, instance=self.instance, proof=proof)
        self._snapshot(e, 'interrupted', authority=False)
        self._retire(e)

    def settle(self, operation: UUID, *, wait_seconds=0):
        """Explicit local drain; cannot adopt unknown owners or reconstruct rights.

        T3 is replayed only as an idempotent persistence command with the ORIGINAL
        result UUID/payload. No socket or probe callback is used on this path.
        """
        self._same_process()
        with self._lock:
            e = self._entries.get(operation)
        if e is None:
            raise Blocked('NETWORK_UNKNOWN_OWNER')
        e.cancel.set()
        if not e.gate.acquire(timeout=max(0, wait_seconds)):
            raise Blocked('NETWORK_OPERATION_BUSY')
        try:
            e.consumed = True
            if e.resolved:
                return
            s = self.store.operation(e.op, self.instance)
            if s is None:
                # Never infer rollback merely from a temporarily invisible row.
                if e.commit_uncertain:
                    if not self.store.transaction_gone(e.uncertain_backend):
                        raise Blocked('NETWORK_ORIGINAL_TRANSACTION_UNRESOLVED')
                    s = self.store.operation(e.op, self.instance)
                if s is None:
                    self._retire(e)
                    return
            if s['instance_id'] != str(self.instance) or s['epoch'] != self.epoch:
                raise Blocked('NETWORK_OWNER_MISMATCH')
            if e.factory_entered and not e.physical_closed:
                # A second close is permitted, never a second connect. A factory
                # which failed without returning a handle remains unknown.
                if e.socket is not None:
                    e.socket.close()
                    e.physical_closed = e.socket.closed is True
                if not e.physical_closed:
                    raise Blocked('NETWORK_PHYSICAL_CLOSURE_UNPROVEN')
            if e.completion is not None:
                self._complete(e)
            else:
                self._release(e)
        except BaseException:
            self.fence()
            raise
        finally:
            e.gate.release()

    def pending_operations(self):
        """Local diagnostic UUIDs only; this is not a permit recovery interface."""
        with self._lock:
            return tuple(e.op for e in self._entries.values() if not e.resolved)


class BarrierCoordinator:
    """Runtime-authorized C1/C2; explicit local owner routing, never remote adoption.

    Controllers supplied here must belong to this process. Unknown owners require
    administrative proof/recovery; no callback reconstructs their permissions.
    """
    def __init__(self, store, controllers=(), *, clock=None):
        self.store = store
        self.controllers = {c.instance: c for c in controllers}
        self.clock = clock or Clock()

    def begin_close(self, identifier, actor, version, intent):
        result = self.store.write('C1', identifier=identifier, actor=actor, version=version, intent=intent)
        state = self.store.identifier(identifier, actor)
        barrier = state['barrier']
        if not barrier or barrier['status'] not in ('closing', 'closed'):
            raise Blocked('NETWORK_C1_CONFIRMATION_FAILED')
        return result

    def finish_close(self, identifier, actor, version, intent, *, wait_seconds=0):
        deadline = self.clock.monotonic() + max(0, wait_seconds)
        state = self.store.identifier(identifier, actor)
        if not state['barrier'] or state['barrier']['status'] not in ('closing', 'closed'):
            raise Blocked('NETWORK_C1_REQUIRED')
        for op in state['pending']:
            owner = self.controllers.get(UUID(op['instance_id']))
            if owner is None:
                raise Blocked('NETWORK_UNKNOWN_OWNER')
            owner.settle(UUID(op['operation_id']), wait_seconds=max(0, deadline - self.clock.monotonic()))
        if self.store.identifier(identifier, actor)['pending']:
            raise Blocked('NETWORK_OPERATION_BUSY')
        result = self.store.write('C2', identifier=identifier, actor=actor, version=version, intent=intent)
        final = self.store.identifier(identifier, actor)
        if final['pending'] or final['barrier']['status'] != 'closed':
            raise Blocked('NETWORK_C2_CONFIRMATION_FAILED')
        return result
