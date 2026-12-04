"""A volatile, one-use grant and a durable pre-effect record per attempt."""
from threading import Event, RLock
import hashlib
import json
from uuid import UUID

from .journal import JournalError
from .service import Problem
from .policy import TargetError


class Coordinator:
    def __init__(self, repository, policy, journal):
        self.repository, self.policy, self.journal = repository, policy, journal
        self.lock = RLock()
        self.state, self.reason = 'STARTING', 'initializing'
        self.lease = None
        self.grants = set()
        self.grant_policies = {}
        self.cancel = Event()
        self.stop = Event()
        self.active_attempt = None

    def public(self):
        with self.lock:
            if self.stop.is_set() and self.state == 'READY':
                return dict(state='BLOCKED', reason='shutting_down')
            return dict(state=self.state, reason=self.reason)

    def block(self, reason='persistence_uncertain'):
        # Cancel first, before waiting for an executor or another transaction.
        self.cancel.set()
        with self.lock:
            self.state, self.reason = 'BLOCKED', reason
            self.grants.clear()
            self.grant_policies.clear()

    def initialize(self, lease):
        with self.lock:
            try:
                if self.journal is None:
                    raise JournalError('journal_unavailable')
                self.lease = lease
                self.journal.acquire()
                if self.journal.read('attempt') or self.journal.read('recovery'):
                    raise JournalError('recovery_required')
                self.repository.bootstrap(self, lease)
                self.journal.establish_owner()
                self.state, self.reason = 'READY', None
            except BaseException as error:
                self.block(str(error) if isinstance(error, JournalError) else 'persistence_uncertain')
                raise

    def require_ready(self):
        if self.state != 'READY' or self.cancel.is_set() or self.stop.is_set() or self.lease is None:
            raise Problem(503, 'discovery_not_ready')

    def prune_grants(self):
        self.repository.prune_grants(self.grants,self.lease)
        for identifier in tuple(self.grant_policies):
            if identifier not in self.grants:
                self.grant_policies.pop(identifier)

    def submit(self, target, identity, *, ports=..., network=None):
        with self.lock:
            self.require_ready()
            effective = self.policy.effective(ports, network=network)
            addresses = effective.targets(target)
            whole_network = any(target.strip() == str(allowed) for allowed in effective.networks)
            if whole_network and effective.job_timeout <= effective.connection_budget_seconds(len(addresses)):
                raise TargetError('discovery_job_timeout_too_short', 'Prazo global insuficiente para a rede inteira.')
            snapshot = self.policy.job_snapshot(ports, network=network)
            try:
                self.prune_grants()
                options = {} if network is None else {'network': network}
                result = self.repository.enqueue(self.policy, target, identity, lease=self.lease, ports=ports, **options)
                # Independent read confirms the durable row before publication.
                self.repository.confirm_admission(UUID(result['id']), snapshot, self.lease)
                self.grant_policies[UUID(result['id'])] = hashlib.sha256(json.dumps(snapshot,sort_keys=True).encode()).hexdigest()
                self.grants.add(UUID(result['id']))
                return result
            except Problem:
                raise
            except BaseException:
                self.block()
                raise

    def begin_attempt(self, identifier, policy_snapshot=None):
        self.require_ready()
        if identifier not in self.grants:
            self.block('state_inconsistent')
            raise Problem(503, 'discovery_not_ready')
        digest=hashlib.sha256(json.dumps(self.policy.snapshot() if policy_snapshot is None else policy_snapshot,sort_keys=True).encode()).hexdigest()
        if self.grant_policies.get(identifier)!=digest:
            self.block('state_inconsistent')
            raise JournalError('policy_authorization_changed')
        # Consume before the claim; a failed claim never restores this grant.
        self.grants.remove(identifier)
        self.grant_policies.pop(identifier)
        if self.journal.read('attempt') is not None:
            raise JournalError('recovery_required')
        self.active_attempt=self.journal.write('attempt', job_id=str(identifier),
                           policy_sha256=digest)

    def network_allowed(self,identifier):
        if self.cancel.is_set() or self.stop.is_set() or self.state!='READY':return False
        try:
            record=self.journal.read('attempt')
            if (record is None or record!=self.active_attempt or record.get('job_id')!=str(identifier)
                    or record['owner']!=self.journal.identity):
                raise JournalError('journal_corrupt')
            return True
        except JournalError as error:
            self.block(str(error));return False

    def complete_attempt(self, identifier):
        if self.cancel.is_set() or self.state != 'READY':
            raise JournalError(self.reason or 'state_inconsistent')
        record = self.journal.read('attempt')
        if record is None or record.get('job_id') != str(identifier) or record['owner'] != self.journal.identity:
            raise JournalError('journal_corrupt')
        self.repository.confirm_terminal(identifier, self.lease)
        if self.cancel.is_set():
            raise JournalError(self.reason or 'state_inconsistent')
        self.journal.archive('attempt')
        self.active_attempt=None

    def close(self):
        self.block('shutting_down' if self.state != 'BLOCKED' else self.reason)
        if self.journal is not None:
            self.journal.release()
