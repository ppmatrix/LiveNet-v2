"""Controller protocols with real isolated PostgreSQL and simulated sockets only."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone, timedelta
from threading import Event, Lock
from uuid import uuid4
import copy
import pickle
import errno

import pytest
from sqlalchemy import text
from sqlalchemy.engine import RootTransaction
from sqlalchemy.exc import DBAPIError

from test_monitoring_storage import pg, store, create, leader, enable, WORKER, sql
from test_discovery import prohibit_real_detection_sockets
from app.network_control.store import PostgresStore, CommitUncertain
from app.network_control.controller import Controller, BarrierCoordinator, Endpoint, Blocked
from app.network_control.recovery import ProcessIdentity, LocalProcessVerifier


class FakeClock:
    def __init__(self):
        self.now = 100.0
        self.wall = datetime.now(timezone.utc)
    def monotonic(self): return self.now
    def utcnow(self): return self.wall + timedelta(seconds=self.now - 100.0)


class FakeSocket:
    def __init__(self, code='connected', *, fail_close=False, action=None):
        self.code, self.fail_close, self.action = code, fail_close, action
        self.calls, self.closed = 0, False
    def connect(self, context):
        context.checkpoint()
        self.calls += 1
        if self.action: self.action(context)
        return self.code
    def close(self):
        if not self.fail_close: self.closed = True


class Right:
    def __init__(self): self.used = False
    def consume(self, operation, endpoint):
        if self.used: return False
        self.used = True
        return True


def storage(s, role=WORKER):
    return PostgresStore(lambda: s.connect(role))


def setup(s):
    check = create(s)['id']; enable(s, check)
    with s.pg.admin.begin() as c:
        sql(c,"UPDATE monitoring.schedule SET anchor_at=clock_timestamp()-interval '60 seconds',next_due_at=clock_timestamp()-interval '1 second' WHERE check_id=:id",id=check)
    owner = leader(s)
    controller = Controller(storage(s), owner.id, owner.epoch, clock=FakeClock())
    return controller, check, owner


def operation(s, op):
    with s.pg.admin.connect() as c:
        return dict(sql(c,'SELECT * FROM network_control.operations WHERE id=:id',id=op).mappings().one())


def job(s):
    # Fixture data only, in the disposable database; no worker consumes it.
    from test_monitoring_storage import discovery_job
    return discovery_job(s)



def test_t1_publication_after_commit_and_independent_confirmation(store,monkeypatch):
    ctl, check, _ = setup(store)
    write = ctl.store.write
    def intercept(phase, **p):
        assert not ctl._permits
        return write(phase, **p)
    ctl.store.write = intercept
    real_commit = RootTransaction.commit
    boundary = [False]
    def during_commit(tx):
        if not boundary[0]:
            boundary[0] = True
            assert not ctl._permits
            op = ctl.pending_operations()[0]
            assert ctl.store.operation(op,ctl.instance) is None
            real_commit(tx)
            assert not ctl._permits
        else:
            real_commit(tx)
    monkeypatch.setattr(RootTransaction,'commit',during_commit)
    permit = ctl.claim_monitoring(check)
    assert permit is not None and len(ctl._permits) == 1
    assert operation(store,ctl.pending_operations()[0])['status'] == 'reserved'


def test_t1_independent_confirmation_failure_never_publishes(store, monkeypatch):
    ctl, check, _ = setup(store)
    monkeypatch.setattr(ctl.store,'operation',lambda *a: (_ for _ in ()).throw(OSError('lost independent read')))
    with pytest.raises(OSError): ctl.claim_monitoring(check)
    assert not ctl._permits
    assert operation(store,ctl.pending_operations()[0])['status'] == 'reserved'


@pytest.mark.parametrize('phase', ['T1','T2','T3'])
@pytest.mark.parametrize('committed', [False, True])
def test_real_commit_uncertainty_never_replays_network(store, monkeypatch, phase, committed):
    ctl, check, _ = setup(store)
    permit = None if phase=='T1' else ctl.claim_monitoring(check)
    original_write = ctl.store.write
    real_commit = RootTransaction.commit
    fault = [True]
    def injected_write(boundary, **p):
        if boundary != phase or not fault[0]: return original_write(boundary, **p)
        def lost(tx):
            fault[0] = False
            if committed: real_commit(tx)
            raise OSError('injected missing COMMIT response')
        with monkeypatch.context() as m:
            m.setattr(RootTransaction,'commit',lost)
            return original_write(boundary, **p)
    monkeypatch.setattr(ctl.store,'write',injected_write)
    sock = FakeSocket()
    with pytest.raises(CommitUncertain):
        if phase=='T1': ctl.claim_monitoring(check)
        else: ctl.execute(permit,lambda:sock)
    assert sock.calls == (1 if phase=='T3' else 0)
    if phase=='T1': assert not ctl._permits
    else:
        with pytest.raises(Blocked): ctl.execute(permit,lambda:sock)
    op=ctl.pending_operations()[0]
    ctl.settle(op)
    assert not ctl.pending_operations()
    assert sock.calls == (1 if phase=='T3' else 0)


def test_transient_permit_not_copyable_reconstructible_or_reusable(store):
    ctl, check, owner = setup(store); permit=ctl.claim_monitoring(check)
    for call in (copy.copy,copy.deepcopy,pickle.dumps):
        with pytest.raises(TypeError): call(permit)
    fresh=Controller(storage(store),owner.id,owner.epoch)
    with pytest.raises(Blocked,match='UNKNOWN_PERMIT'): fresh.execute(permit,FakeSocket)
    sock=FakeSocket();ctl.execute(permit,lambda:sock)
    with pytest.raises(Blocked): ctl.execute(permit,lambda:sock)
    assert sock.calls==1 and sock.closed


def test_t2_confirmation_fails_before_socket_factory(store,monkeypatch):
    ctl, check, _=setup(store);permit=ctl.claim_monitoring(check)
    monkeypatch.setattr(ctl.store,'operation',lambda *a: None)
    invoked=[]
    with pytest.raises(Blocked):ctl.execute(permit,lambda:invoked.append(True))
    assert not invoked


def test_close_failure_preserves_slot_until_physical_ack(store):
    ctl,check,_=setup(store);permit=ctl.claim_monitoring(check);sock=FakeSocket(fail_close=True)
    with pytest.raises(Blocked,match='CLOSURE'):ctl.execute(permit,lambda:sock)
    op=ctl.pending_operations()[0]
    assert operation(store,op)['status']=='uncertain'
    with pytest.raises(Blocked):ctl.settle(op)
    sock.fail_close=False;ctl.settle(op)
    assert operation(store,op)['closure_proof']=='socket_closed' and sock.calls==1


def test_factory_exception_never_claims_no_socket_created(store):
    ctl,check,_=setup(store);permit=ctl.claim_monitoring(check)
    def fail():raise OSError('unknown partially constructed socket')
    with pytest.raises(OSError):ctl.execute(permit,fail)
    with pytest.raises(Blocked,match='CLOSURE'):ctl.settle(ctl.pending_operations()[0])


def test_leadership_loss_fences_no_more_connects(store):
    ctl,check,owner=setup(store);permit=ctl.claim_monitoring(check)
    owner.connection.close()
    with pytest.raises(Blocked):ctl.guard()
    with pytest.raises(Blocked):ctl.execute(permit,FakeSocket)
    op=ctl.pending_operations()[0];assert operation(store,op)['status']=='reserved'
    ctl.settle(op)
    assert operation(store,op)['closure_proof']=='no_socket_created'


def test_absolute_deadline_is_not_refreshed(store):
    ctl,check,_=setup(store);permit=ctl.claim_monitoring(check)
    def delayed(ctx):
        first=ctx.deadline
        ctl.clock.now+=4
        assert ctx.deadline==first
    sock=FakeSocket(action=delayed)
    ctl.execute(permit,lambda:sock)
    with store.pg.admin.connect() as c:
        assert sql(c,'SELECT technical_code FROM monitoring.results').scalar_one()=='timeout'
    assert sock.calls==1 and sock.closed


def test_c1_drains_unused_permit_and_c2_prevents_any_new_effect(store):
    ctl,check,_=setup(store);permit=ctl.claim_monitoring(check)
    barrier=BarrierCoordinator(storage(store,'mon_test_runtime'),(ctl,));intent=uuid4()
    barrier.begin_close(store.identifier,store.actor,1,intent)
    barrier.finish_close(store.identifier,store.actor,1,intent)
    with pytest.raises(Blocked):ctl.execute(permit,FakeSocket)
    with pytest.raises(Exception):ctl.claim_monitoring(check)
    state=barrier.store.identifier(store.identifier,store.actor)
    assert state['barrier']['status']=='closed' and not state['pending']


def test_c1_t2_socket_race_c2_waits_for_physical_quiescence(store):
    ctl,check,_=setup(store);permit=ctl.claim_monitoring(check)
    barrier=BarrierCoordinator(storage(store,'mon_test_runtime'),(ctl,));intent=uuid4()
    entered=Event();release=Event()
    def active(ctx):
        entered.set();assert release.wait(4)
        assert ctx.cancelled.is_set()
    sock=FakeSocket(action=active)
    with ThreadPoolExecutor(max_workers=1) as pool:
        future=pool.submit(ctl.execute,permit,lambda:sock)
        assert entered.wait(4)
        barrier.begin_close(store.identifier,store.actor,1,intent)
        with pytest.raises(Blocked,match='BUSY'):barrier.finish_close(store.identifier,store.actor,1,intent)
        assert not sock.closed
        release.set();future.result(timeout=5)
    barrier.finish_close(store.identifier,store.actor,1,intent)
    assert sock.closed and sock.calls==1


def test_c1_between_t2_and_factory_blocks_start(store,monkeypatch):
    ctl,check,_=setup(store);permit=ctl.claim_monitoring(check)
    barrier=BarrierCoordinator(storage(store,'mon_test_runtime'),(ctl,));intent=uuid4()
    original=ctl.store.write
    def after_t2(phase,**p):
        result=original(phase,**p)
        if phase=='T2':barrier.begin_close(store.identifier,store.actor,1,intent)
        return result
    monkeypatch.setattr(ctl.store,'write',after_t2)
    invoked=[]
    with pytest.raises(Blocked):ctl.execute(permit,lambda:invoked.append(1))
    assert not invoked
    barrier.finish_close(store.identifier,store.actor,1,intent)


def test_unknown_owner_blocks_c2_without_ttl_release(store):
    ctl,check,_=setup(store);ctl.claim_monitoring(check)
    barrier=BarrierCoordinator(storage(store,'mon_test_runtime'));intent=uuid4()
    barrier.begin_close(store.identifier,store.actor,1,intent)
    for _ in range(2):
        with pytest.raises(Blocked,match='UNKNOWN_OWNER'):barrier.finish_close(store.identifier,store.actor,1,intent)
    assert len(barrier.store.identifier(store.identifier,store.actor)['pending'])==1


def test_combined_budget_ten_under_concurrent_controller_admissions(store):
    mon,check,_=setup(store);mon.claim_monitoring(check)
    owner=leader(store,'discovery')
    disc=Controller(storage(store,'mon_test_runtime'),owner.id,owner.epoch)
    ident=job(store)
    def reserve(n):
        return disc.reserve_discovery(ident,Endpoint('lab',f'10.42.0.{30+n}',22),Right())
    with ThreadPoolExecutor(max_workers=8) as pool:
        permits=list(pool.map(reserve,range(20)))
    assert sum(p is not None for p in permits)==9
    with store.pg.admin.connect() as c:
        assert sql(c,"SELECT count(*) FROM network_control.operations WHERE status='reserved'").scalar_one()==10
    for op in disc.pending_operations():disc.settle(op)
    for op in mon.pending_operations():mon.settle(op)
    assert not disc.pending_operations() and not mon.pending_operations()


def test_same_endpoint_atomic_across_domains(store):
    mon,check,_=setup(store)
    owner=leader(store,'discovery');disc=Controller(storage(store,'mon_test_runtime'),owner.id,owner.epoch)
    ident=job(store);start=Event()
    def monitoring():start.wait(3);return mon.claim_monitoring(check)
    def discovery():start.wait(3);return disc.reserve_discovery(ident,Endpoint('lab','10.42.0.9',22),Right())
    with ThreadPoolExecutor(max_workers=2) as pool:
        a=pool.submit(monitoring);b=pool.submit(discovery);start.set()
        results=[a.result(timeout=8),b.result(timeout=8)]
    assert sum(p is not None for p in results)==1
    with store.pg.admin.connect() as c:
        assert sql(c,"SELECT count(*) FROM network_control.operations WHERE status='reserved'").scalar_one()==1


def test_discovery_requires_original_right_and_never_changes_observations(store):
    owner=leader(store,'discovery');ctl=Controller(storage(store,'mon_test_runtime'),owner.id,owner.epoch)
    ident=job(store);right=Right()
    a=ctl.reserve_discovery(ident,Endpoint('lab','10.42.0.20',22),right)
    b=ctl.reserve_discovery(ident,Endpoint('lab','10.42.0.21',22),right)
    sock=FakeSocket();assert ctl.execute(a,lambda:sock)=='connected'
    invoked=[]
    with pytest.raises(Blocked,match='DISCOVERY_PERMISSION'):ctl.execute(b,lambda:invoked.append(True))
    assert sock.calls==1 and not invoked
    ctl.settle(ctl.pending_operations()[0])
    with store.pg.admin.connect() as c:
        assert sql(c,'SELECT count(*) FROM discovery.observations').scalar_one()==0
        assert sql(c,'SELECT count(*) FROM discovery.decisions').scalar_one()==0
        assert sql(c,"SELECT status FROM discovery.jobs WHERE id=:id",id=ident).scalar_one()=='running'


def test_two_executors_cannot_consume_one_permit(store):
    ctl,check,_=setup(store);permit=ctl.claim_monitoring(check);sock=FakeSocket()
    def execute():
        try:return ctl.execute(permit,lambda:sock)
        except Blocked:return 'blocked'
    with ThreadPoolExecutor(max_workers=2) as pool:outcomes=list(pool.map(lambda _:execute(),range(2)))
    assert outcomes.count('blocked')==1 and sock.calls==1


def test_c1_during_factory_then_c2_blocks_until_local_capability_revoked(store):
    ctl,check,_=setup(store);permit=ctl.claim_monitoring(check)
    barrier=BarrierCoordinator(storage(store,'mon_test_runtime'),(ctl,));intent=uuid4();sock=FakeSocket()
    def factory():
        barrier.begin_close(store.identifier,store.actor,1,intent)
        with pytest.raises(Blocked,match='BUSY'):barrier.finish_close(store.identifier,store.actor,1,intent)
        return sock
    with pytest.raises(Blocked,match='CANCELLED'):ctl.execute(permit,factory)
    assert sock.calls==0 and sock.closed
    barrier.finish_close(store.identifier,store.actor,1,intent)
    assert barrier.store.identifier(store.identifier,store.actor)['barrier']['status']=='closed'


def test_active_leadership_loss_signals_cancellation_and_never_releases_early(store):
    ctl,check,owner=setup(store);permit=ctl.claim_monitoring(check);entered=Event();release=Event()
    def active(ctx):
        entered.set();assert release.wait(4)
        assert ctx.cancelled.is_set()
    sock=FakeSocket(action=active)
    with ThreadPoolExecutor(max_workers=1) as pool:
        future=pool.submit(ctl.execute,permit,lambda:sock)
        assert entered.wait(4);owner.connection.close()
        with pytest.raises(Blocked):ctl.guard()
        assert operation(store,ctl.pending_operations()[0])['status']=='in_flight' and not sock.closed
        release.set();assert future.result(timeout=6)=='stale_leadership'
    assert sock.closed and sock.calls==1
    with pytest.raises(Blocked):ctl.execute(permit,lambda:sock)


def test_controller_rejects_inherited_process_identity(store,monkeypatch):
    import app.network_control.controller as module
    ctl,check,_=setup(store);permit=ctl.claim_monitoring(check)
    monkeypatch.setattr(module.os,'getpid',lambda:ctl._pid+1)
    with pytest.raises(Blocked,match='PROCESS_CHANGED'):ctl.execute(permit,FakeSocket)


def absent_pidfd(pid, flags):
    raise ProcessLookupError(errno.ESRCH, "simulated absent PID")


def fake_proc(tmp_path,identity,ticks=None):
    proc=tmp_path/'proc';(proc/'sys/kernel/random').mkdir(parents=True)
    (proc/'sys/kernel/random/boot_id').write_text(str(identity.boot_id))
    (proc/'self').mkdir();(proc/'self/stat').write_text('fixture')
    (proc/str(identity.os_pid)).mkdir()
    stat=proc/str(identity.os_pid)/'stat'
    stat.write_text(f'{identity.os_pid} (fake process) S '+('0 '*18)+str(ticks or identity.start_ticks))
    return proc,stat


def test_recovery_physical_identity_and_db_proof_are_both_required(store,tmp_path):
    ctl,check,owner=setup(store);ctl.claim_monitoring(check);op=ctl.pending_operations()[0]
    identity=ProcessIdentity(owner.id,owner.host,owner.boot,777,1)
    proc,stat=fake_proc(tmp_path,identity)
    verifier=LocalProcessVerifier(identity.host_id,proc_root=proc,pidfd_open=absent_pidfd)
    admin=storage(store,'mon_test_admin');plan=uuid4()
    with pytest.raises(RuntimeError,match='UNPROVEN'):admin.recover(plan,identity,verifier)
    stat.unlink()
    # OS proof alone cannot override the original live PostgreSQL session.
    with pytest.raises(Exception,match='PREVIOUS_SESSION'):admin.recover(plan,identity,verifier)
    owner.connection.close()
    assert admin.recover(plan,identity,verifier)=='RECOVERED'
    assert admin.recover(plan,identity,verifier)=='ALREADY_CLEAN'
    assert operation(store,op)['closure_proof']=='owner_dead'
    assert verifier.prove_dead(ProcessIdentity(owner.id,uuid4(),owner.boot,777,1)) is None


@pytest.mark.parametrize('condition',['alive','reused','reboot','malformed','unmounted'])
def test_process_identity_proof_is_conservative(tmp_path,condition):
    identity=ProcessIdentity(uuid4(),uuid4(),uuid4(),777,123)
    proc,stat=fake_proc(tmp_path,identity)
    verifier=LocalProcessVerifier(identity.host_id,proc_root=proc,pidfd_open=absent_pidfd)
    if condition=='reused':stat.write_text('777 (new process) S '+('0 '*18)+'456')
    if condition=='reboot':(proc/'sys/kernel/random/boot_id').write_text(str(uuid4()))
    if condition=='malformed':stat.write_text('unreadable format')
    if condition=='unmounted':stat.unlink();(proc/'self/stat').unlink()
    assert (verifier.prove_dead(identity) is not None)==(condition in ('reused','reboot'))


def test_independent_confirmation_interfaces_are_delimited(store):
    ctl,check,owner=setup(store);ctl.claim_monitoring(check);op=ctl.pending_operations()[0]
    assert storage(store).operation(op,owner.id)['authoritative'] is True
    other=leader(store,'discovery')
    assert storage(store,'mon_test_runtime').operation(op,other.id) is None
    with store.connect(WORKER) as c:
        with pytest.raises(Exception,match='permission denied'):
            sql(c,'SELECT * FROM network_control.operations')
    with store.connect(WORKER) as c:
        with pytest.raises(Exception,match='permission denied'):
            sql(c,'SELECT network_control.inspect_recovery(:p)',p=uuid4())


def test_uncertain_persistence_fences_new_admissions_and_no_probe_retry(store,monkeypatch):
    ctl,check,_=setup(store);permit=ctl.claim_monitoring(check)
    original=ctl.store.write
    def lost(phase,**params):
        value=original(phase,**params)
        if phase=='T3':raise CommitUncertain(phase)
        return value
    monkeypatch.setattr(ctl.store,'write',lost)
    sock=FakeSocket()
    with pytest.raises(CommitUncertain):ctl.execute(permit,lambda:sock)
    with pytest.raises(Blocked,match='FENCED'):ctl.claim_monitoring(check)
    assert sock.calls==1
    monkeypatch.setattr(ctl.store,'write',original)
    ctl.settle(ctl.pending_operations()[0])
    assert not ctl.pending_operations() and sock.calls==1


def test_c1_uncertain_commit_never_claims_c2_success(store,monkeypatch):
    ctl,check,_=setup(store);permit=ctl.claim_monitoring(check)
    barrier=BarrierCoordinator(storage(store,'mon_test_runtime'),(ctl,));intent=uuid4()
    original=barrier.store.write
    def lost(phase,**params):
        value=original(phase,**params)
        if phase=='C1':raise CommitUncertain(phase)
        return value
    monkeypatch.setattr(barrier.store,'write',lost)
    with pytest.raises(CommitUncertain):barrier.begin_close(store.identifier,store.actor,1,intent)
    assert barrier.store.identifier(store.identifier,store.actor)['barrier']['status']=='closing'
    invoked=[]
    with pytest.raises(DBAPIError,match='MON_IDENTIFIER_CLOSING'):
        ctl.execute(permit,lambda:invoked.append(True))
    assert not invoked
    monkeypatch.setattr(barrier.store,'write',original)
    barrier.finish_close(store.identifier,store.actor,1,intent)


def test_c2_lost_response_is_confirmable_without_duplicate_closure_audit(store,monkeypatch):
    ctl,check,_=setup(store);ctl.claim_monitoring(check)
    barrier=BarrierCoordinator(storage(store,'mon_test_runtime'),(ctl,));intent=uuid4()
    barrier.begin_close(store.identifier,store.actor,1,intent)
    original=barrier.store.write
    def lost(phase,**params):
        value=original(phase,**params)
        if phase=='C2':raise CommitUncertain(phase)
        return value
    monkeypatch.setattr(barrier.store,'write',lost)
    with pytest.raises(CommitUncertain):barrier.finish_close(store.identifier,store.actor,1,intent)
    assert barrier.store.identifier(store.identifier,store.actor)['barrier']['status']=='closed'
    monkeypatch.setattr(barrier.store,'write',original)
    barrier.finish_close(store.identifier,store.actor,2,intent)
    with store.pg.admin.connect() as c:
        assert sql(c,"SELECT count(*) FROM audit.events WHERE action='inventory.identifier.closed'").scalar_one()==1


@pytest.mark.parametrize('lookup',['hidden_live','permission_denied','ambiguous_missing'])
def test_procfs_missing_pid_is_not_sufficient_proof(tmp_path,lookup):
    import os
    identity=ProcessIdentity(uuid4(),uuid4(),uuid4(),777,123)
    proc,stat=fake_proc(tmp_path,identity);stat.unlink()
    def lookup_pidfd(pid,flags):
        if lookup=='hidden_live':return os.open('/dev/null',os.O_RDONLY)
        if lookup=='permission_denied':raise PermissionError(errno.EPERM,'simulated restriction')
        raise ProcessLookupError(errno.ENOENT,'ambiguous lookup')
    verifier=LocalProcessVerifier(identity.host_id,proc_root=proc,pidfd_open=lookup_pidfd)
    assert verifier.prove_dead(identity) is None


def test_t1_absent_row_is_not_rollback_proof_while_original_session_can_commit(store,monkeypatch):
    ctl,check,_=setup(store)
    original=store.connect(WORKER)
    pid=sql(original,'SELECT pg_backend_pid()').scalar_one();original.commit()
    def uncertain(phase,**params):raise CommitUncertain(phase,pid)
    monkeypatch.setattr(ctl.store,'write',uncertain)
    with pytest.raises(CommitUncertain):ctl.claim_monitoring(check)
    op=ctl.pending_operations()[0]
    assert ctl.store.operation(op,ctl.instance) is None
    with pytest.raises(Blocked,match='ORIGINAL_TRANSACTION'):ctl.settle(op)
    original.close()
    ctl.settle(op)
    assert not ctl.pending_operations() and not ctl._permits


def test_autocommit_factory_is_rejected_before_any_admission(store):
    ctl,check,owner=setup(store)
    bad=PostgresStore(lambda:store.connect(WORKER).execution_options(isolation_level='AUTOCOMMIT'))
    invalid=Controller(bad,owner.id,owner.epoch)
    with pytest.raises(ValueError,match='TRANSACTIONAL_CONNECTION'):invalid.claim_monitoring(check)
    assert not invalid._permits
    with store.pg.admin.connect() as c:
        assert sql(c,'SELECT count(*) FROM network_control.operations').scalar_one()==0
    assert ctl.claim_monitoring(check) is not None
