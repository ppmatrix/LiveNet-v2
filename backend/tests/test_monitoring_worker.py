"""Monitoring scheduler/executor with real disposable PostgreSQL and fake TCP."""
from concurrent.futures import wait
from datetime import datetime, timezone, timedelta
from threading import Event
from types import SimpleNamespace
from uuid import uuid4, UUID
import errno
import json
import time

import pytest
from sqlalchemy import text
from sqlalchemy.engine import RootTransaction

from test_monitoring_storage import pg, store, sql, create, enable, WORKER, leader, claim, discovery_job
from test_discovery import prohibit_real_detection_sockets
from test_network_controller import storage
from app.monitoring.worker import Scheduler, Executor, LEADER_KEY
from app.monitoring.tcp import MonitoringSocket, classify
from app.network_control.controller import Blocked, Endpoint, RunContext
from app.network_control.store import CommitUncertain


class Raw:
    def __init__(self, number=0, *, error=None, fail_close=False):
        self.number, self.error, self.fail_close = number, error, fail_close
        self.calls, self.closed = 0, False
    def setblocking(self,value):assert value is False
    def connect_ex(self,endpoint):
        assert not self.closed
        self.calls+=1
        if self.error:raise self.error
        return self.number
    def getsockopt(self,*args):return self.number
    def close(self):
        if self.fail_close:raise OSError('simulated close failure')
        self.closed=True


@pytest.fixture
def worker(store):
    schedulers=[];raws=[]
    def make(**kw):
        def factory(*args):
            r=Raw();raws.append(r);return r
        scheduler=Scheduler(storage(store),uuid4(),socket_factory=kw.pop('socket_factory',factory),**kw)
        schedulers.append(scheduler);return scheduler
    yield SimpleNamespace(s=store,make=make,raws=raws)
    for scheduler in schedulers:scheduler.close(timeout=5)


def due(s,check,seconds=60):
    with s.pg.admin.begin() as c:
        sql(c,"UPDATE monitoring.schedule SET anchor_at=clock_timestamp()-make_interval(secs=>:seconds),next_due_at=clock_timestamp()-interval '1 second' WHERE check_id=:id",id=check,seconds=seconds)


def finish(w):
    done,pending=wait(tuple(w.futures),timeout=8)
    assert not pending
    for f in done:f.result()
    w.tick()  # Harvest/leadership check, never another occurrence before due.


def test_defaults_initial_unknown_and_disabled_never_run(worker):
    f=worker;check=create(f.s)['id'];w=f.make();w.start()
    assert w.state=='READY' and w.tick()==0 and not f.raws
    with f.s.pg.admin.connect() as c:
        assert sql(c,'SELECT interval_seconds,timeout_ms FROM monitoring.check_versions').one()==(60,3000)
        assert sql(c,'SELECT confirmed_state FROM monitoring.states').scalar_one()=='unknown'
        assert sql(c,'SELECT count(*) FROM monitoring.runs').scalar_one()==0
    assert w.close() and w.state=='STOPPED'


def test_first_occurrence_only_after_interval(worker):
    f=worker;check=create(f.s)['id'];enable(f.s,check);w=f.make();w.start()
    assert w.tick()==0
    with f.s.pg.admin.connect() as c:
        assert sql(c,'SELECT extract(epoch FROM(next_due_at-anchor_at)) FROM monitoring.schedule').scalar_one()>=60
    due(f.s,check);assert w.tick()==1;finish(w)
    assert len(f.raws)==1 and f.raws[0].calls==1 and f.raws[0].closed
    assert w.tick()==0


def test_late_schedule_selects_current_slot_once_without_backlog(worker):
    f=worker;check=create(f.s)['id'];enable(f.s,check);due(f.s,check,seconds=3600)
    w=f.make();w.start();assert not f.raws
    assert w.tick()==1;finish(w)
    for _ in range(3):assert w.tick()==0
    with f.s.pg.admin.connect() as c:
        assert sql(c,'SELECT count(*),max(sequence) FROM monitoring.runs').one()==(1,1)
        assert sql(c,'SELECT next_due_at>clock_timestamp() FROM monitoring.schedule').scalar_one()


def test_leader_unique_clean_retirement_and_no_restart_replay(worker):
    f=worker;check=create(f.s)['id'];enable(f.s,check);due(f.s,check)
    w=f.make();w.start();other=f.make()
    with pytest.raises(Blocked):other.start()
    assert other.state=='BLOCKED'
    assert w.tick()==1;finish(w);assert w.close()
    fresh=f.make();fresh.start();assert fresh.epoch>w.epoch
    assert fresh.tick()==0 and len(f.raws)==1


def test_crashed_owner_not_adopted_even_when_leader_session_disappears(worker):
    f=worker;w=f.make();w.start();w.leader.close();w.leader=None
    new=f.make()
    with pytest.raises(Exception,match='PREVIOUS_OWNER_UNRESOLVED'):new.start()
    assert not f.raws and new.state=='BLOCKED'


def test_leadership_loss_blocks_before_claim(worker):
    f=worker;check=create(f.s)['id'];enable(f.s,check);due(f.s,check)
    w=f.make();w.start();w.leader.execute(text('SELECT pg_advisory_unlock(:k)'),dict(k=LEADER_KEY));w.leader.rollback()
    with pytest.raises(Blocked):w.tick()
    assert w.state=='BLOCKED' and not f.raws
    with f.s.pg.admin.connect() as c:assert sql(c,'SELECT count(*) FROM monitoring.runs').scalar_one()==0


def test_unavailable_database_is_fail_closed(worker,monkeypatch):
    f=worker;w=f.make()
    monkeypatch.setattr(w.store,'connect',lambda:(_ for _ in ()).throw(OSError('unavailable fake database')))
    with pytest.raises(OSError):w.start()
    assert w.state=='BLOCKED' and not f.raws


@pytest.mark.parametrize('clock',['database','monotonic','anchor'])
def test_incoherent_clock_blocks_before_attempt(worker,monkeypatch,clock):
    f=worker;check=create(f.s)['id'];enable(f.s,check);w=f.make();w.start()
    if clock=='database':w.last_utc=datetime.now(timezone.utc)+timedelta(days=1)
    elif clock=='monotonic':w.last_monotonic=w.clock.monotonic()+60
    else:
        with f.s.pg.admin.begin() as c:sql(c,"UPDATE monitoring.schedule SET anchor_at=clock_timestamp()+interval '1 day' WHERE check_id=:id",id=check)
    with pytest.raises(Exception):w.tick()
    assert w.state=='BLOCKED' and not f.raws


@pytest.mark.parametrize('phase',['T1','T2','T3'])
@pytest.mark.parametrize('committed',[False,True])
def test_scheduler_uncertain_commit_never_replays(worker,monkeypatch,phase,committed):
    from threading import get_ident
    f=worker;raw=Raw();w=f.make(socket_factory=lambda *args:raw)
    check=create(f.s)['id'];enable(f.s,check);due(f.s,check);w.start()
    original=w.store.write;commit=RootTransaction.commit;injected=[False]
    def write(boundary,**params):
        if boundary!=phase or injected[0]:return original(boundary,**params)
        owner=get_ident()
        def lost(tx):
            if get_ident()!=owner:return commit(tx)
            injected[0]=True
            if committed:commit(tx)
            raise OSError('lost COMMIT response')
        with monkeypatch.context() as m:
            m.setattr(RootTransaction,'commit',lost)
            return original(boundary,**params)
    monkeypatch.setattr(w.store,'write',write)
    if phase=='T1':
        with pytest.raises(CommitUncertain):w.tick()
    else:
        assert w.tick()==1
        done,pending=wait(tuple(w.futures),timeout=8);assert not pending
        with pytest.raises(CommitUncertain):w.tick()
    assert w.state=='BLOCKED' and raw.calls==(1 if phase=='T3' else 0)
    with pytest.raises(Blocked):w.tick()
    assert not w.close()
    assert raw.calls==(1 if phase=='T3' else 0)


@pytest.mark.parametrize('number,code,eligible,success',[
    (0,'connected',True,True),(errno.ECONNREFUSED,'refused',True,False),
    (errno.ETIMEDOUT,'timeout',True,False),(errno.ENETUNREACH,'network_error',True,False),
    (errno.EMFILE,'local_error',False,False),(98765,'unclassified_error',False,False)])
def test_executor_classification_and_resource_version_preserved(worker,number,code,eligible,success):
    f=worker;raw=Raw(number);w=f.make(socket_factory=lambda *args:raw)
    check=create(f.s)['id'];enable(f.s,check);due(f.s,check);w.start();assert w.tick()==1;finish(w)
    with f.s.pg.admin.connect() as c:
        assert sql(c,'SELECT technical_code,eligible,success FROM monitoring.results').one()==(code,eligible,success)
        assert sql(c,'SELECT row_version FROM inventory.resources').scalar_one()==1
    assert raw.calls==1 and raw.closed


def test_hysteresis_3_2_with_inelegible_and_opposite_resets(worker):
    f=worker;numbers=iter([errno.ECONNREFUSED,errno.ECONNREFUSED,errno.EMFILE,
                          errno.ECONNREFUSED,errno.ECONNREFUSED,errno.ECONNREFUSED,0,0,0])
    def factory(*args):return Raw(next(numbers))
    w=f.make(socket_factory=factory);check=create(f.s)['id'];enable(f.s,check);w.start()
    expected=['unknown','unknown','unknown','unknown','unknown','down','down','up','up']
    for state in expected:
        due(f.s,check);assert w.tick()==1;finish(w)
        with f.s.pg.admin.connect() as c:assert sql(c,'SELECT confirmed_state FROM monitoring.states').scalar_one()==state
    with f.s.pg.admin.connect() as c:
        assert sql(c,'SELECT count(*) FROM monitoring.transitions').scalar_one()==2
        assert sql(c,'SELECT last_processed_sequence FROM monitoring.states').scalar_one()==9
        assert sql(c,'SELECT row_version FROM inventory.resources').scalar_one()==1


def test_capacity_skip_has_no_tcp_evidence_and_no_immediate_retry(worker):
    f=worker;d=leader(f.s,'discovery');job=discovery_job(f.s)
    for n in range(10):f.s.call('network_control.reserve_operation',o=uuid4(),i=d.id,ns='lab',ip=f'10.42.0.{30+n}',port=22,j=job)
    check=create(f.s)['id'];enable(f.s,check);due(f.s,check);w=f.make();w.start()
    assert w.tick()==0 and w.tick()==0 and not f.raws
    with f.s.pg.admin.connect() as c:
        assert sql(c,'SELECT status FROM monitoring.runs').scalar_one()=='skipped_capacity'
        assert sql(c,'SELECT count(*) FROM monitoring.results').scalar_one()==0


def test_endpoint_reserved_by_discovery_prevents_monitoring_connect(worker):
    f=worker;d=leader(f.s,'discovery');j=discovery_job(f.s)
    f.s.call('network_control.reserve_operation',o=uuid4(),i=d.id,ns='lab',ip='10.42.0.9',port=22,j=j)
    check=create(f.s)['id'];enable(f.s,check);due(f.s,check);w=f.make();w.start()
    assert w.tick()==0 and not f.raws


def test_closed_ipv4_prevents_scheduler_claim(worker):
    f=worker;check=create(f.s)['id'];enable(f.s,check);due(f.s,check)
    intent=uuid4();f.s.call('network_control.begin_identifier_close',id=f.s.identifier,a=f.s.actor,v=1,k=intent)
    f.s.call('network_control.finish_identifier_close',id=f.s.identifier,a=f.s.actor,v=1,k=intent)
    w=f.make();w.start();assert w.tick()==0 and not f.raws


def test_scheduler_local_pool_is_ten_and_never_queues_an_eleventh(worker):
    f=worker;checks=[]
    for n in range(11):
        ident=uuid4();ip=f'10.42.0.{20+n}'
        with f.s.pg.admin.begin() as c:
            sql(c,"INSERT INTO inventory.resource_identifiers SELECT (jsonb_populate_record(NULL::inventory.resource_identifiers,to_jsonb(z)||jsonb_build_object('id',CAST(:id AS uuid),'identifier_value',CAST(:ip AS text),'normalized_value',CAST(:ip AS text)))).* FROM inventory.resource_identifiers z WHERE id=:source",id=ident,ip=ip,source=f.s.identifier)
        r=f.s.call('monitoring.create_check',id=uuid4(),r=f.s.rid,a=f.s.actor,k=uuid4(),cfg=json.dumps(dict(identifier_id=str(ident),namespace='lab',port=22,timeout_ms=10000)))
        enable(f.s,r['id']);due(f.s,r['id']);checks.append(r['id'])
    release=Event();entered=Event();raws=[]
    def factory(*args):
        r=Raw(errno.EINPROGRESS);r.getsockopt=lambda *args:0
        raws.append(r)
        if len(raws)==10:entered.set()
        return r
    def poll(r,wr,x,timeout):return ([],wr,[]) if release.wait(timeout) else ([],[],[])
    w=f.make(socket_factory=factory,select_ready=poll);w.start()
    try:
        assert w.tick()==10 and entered.wait(8)
        assert w.tick()==0 and len(w.futures)==10
        with f.s.pg.admin.connect() as c:
            assert sql(c,'SELECT count(*) FROM monitoring.runs').scalar_one()==10
            assert sql(c,"SELECT count(*) FROM network_control.operations WHERE status='in_flight'").scalar_one()==10
    finally:release.set()
    done,pending=wait(tuple(w.futures),timeout=10);assert not pending
    assert w.tick()==1
    finish(w)
    assert len(raws)==11 and all(r.calls==1 and r.closed for r in raws)


def test_cancelled_socket_creates_no_tcp_result_and_clean_stop_retires(worker):
    f=worker;raw=Raw(errno.EINPROGRESS);entered=Event()
    def poll(r,wr,x,timeout):entered.set();Event().wait(timeout);return [],[],[]
    w=f.make(socket_factory=lambda *args:raw,select_ready=poll)
    check=create(f.s)['id'];enable(f.s,check);due(f.s,check);w.start();assert w.tick()==1
    assert entered.wait(5);assert w.close(timeout=8)
    assert raw.closed and raw.calls==1
    with f.s.pg.admin.connect() as c:
        assert sql(c,'SELECT count(*) FROM monitoring.results').scalar_one()==0
        assert sql(c,'SELECT status FROM monitoring.runs').scalar_one()=='interrupted'
        assert sql(c,'SELECT status FROM network_control.instances').scalar_one()=='closed'


def test_failed_close_preserves_evidence_without_automatic_recovery(worker):
    f=worker;raw=Raw(fail_close=True);w=f.make(socket_factory=lambda *args:raw)
    check=create(f.s)['id'];enable(f.s,check);due(f.s,check);w.start();assert w.tick()==1
    wait(tuple(w.futures),timeout=5)
    with pytest.raises(OSError):w.tick()
    assert not w.close() and not raw.closed
    with f.s.pg.admin.connect() as c:
        assert sql(c,'SELECT status FROM network_control.operations').scalar_one()=='uncertain'
        assert sql(c,'SELECT count(*) FROM monitoring.results').scalar_one()==0
    raw.fail_close=False
    w.controller.settle(w.controller.pending_operations()[0])  # Explicit local proof, no probe.
    assert raw.closed and raw.calls==1


def test_close_reports_background_commit_error_even_without_next_tick(worker,monkeypatch):
    f=worker;w=f.make();check=create(f.s)['id'];enable(f.s,check);due(f.s,check);w.start()
    original=w.store.write
    def uncertain(phase,**p):
        if phase=='T3':raise CommitUncertain(phase)
        return original(phase,**p)
    monkeypatch.setattr(w.store,'write',uncertain)
    assert w.tick()==1;wait(tuple(w.futures),timeout=5)
    assert w.state=='READY'  # Error has not yet been harvested.
    assert not w.close() and w.state=='BLOCKED'
    with f.s.pg.admin.connect() as c:
        assert sql(c,'SELECT status FROM network_control.operations').scalar_one()=='in_flight'


def test_freshness_is_derived_and_duplicate_result_is_idempotent(worker):
    f=worker;w=f.make();check=create(f.s)['id'];enable(f.s,check);due(f.s,check);w.start();assert w.tick()==1;finish(w)
    with f.s.pg.admin.begin() as c:
        result=dict(sql(c,'SELECT * FROM monitoring.results').mappings().one())
        # Fixture aging only: results remain immutable; state query derives STALE.
        sql(c,"UPDATE monitoring.states SET last_eligible_completed_at=clock_timestamp()-interval '181 seconds'")
    kwargs=dict(run=result['run_id'],op=result['operation_id'],instance=w.instance,result=result['id'],
                code=result['technical_code'],completed=result['completed_at'],duration=result['duration_ms'])
    w.store.write('T3',**kwargs)
    state=f.s.call('monitoring.read_state',check=check)
    assert state['freshness']=='stale' and state['confirmed_state']=='unknown'
    with f.s.pg.admin.connect() as c:
        assert sql(c,'SELECT count(*) FROM monitoring.results').scalar_one()==1
        assert sql(c,'SELECT count(*) FROM monitoring.transitions').scalar_one()==0
        assert sql(c,'SELECT row_version FROM inventory.resources').scalar_one()==1
    assert len(f.raws)==1


@pytest.mark.parametrize('number', [errno.EACCES,errno.EPERM,errno.EADDRNOTAVAIL,errno.ENOMEM,errno.ENOBUFS])
def test_local_errors_never_qualify_as_service_failure(number):
    assert classify(number)=='local_error'


def test_opposite_evidence_resets_consecutive_counters(worker):
    f=worker;numbers=iter([0,errno.ECONNREFUSED,0,0,errno.ECONNREFUSED,0])
    w=f.make(socket_factory=lambda *args:Raw(next(numbers)))
    check=create(f.s)['id'];enable(f.s,check);w.start()
    for _ in range(6):due(f.s,check);assert w.tick()==1;finish(w)
    with f.s.pg.admin.connect() as c:
        assert sql(c,'SELECT confirmed_state,failure_count,success_count FROM monitoring.states').one()==('up',0,1)
        assert sql(c,'SELECT count(*) FROM monitoring.transitions').scalar_one()==1


def test_transport_late_writable_and_poll_cancellation_are_not_success():
    from app.network_control.controller import Endpoint, RunContext
    clock=SimpleNamespace(now=10.0);clock.monotonic=lambda:clock.now
    event=Event();raw=Raw(errno.EINPROGRESS);raw.getsockopt=lambda *args:0
    def late(r,w,x,t):clock.now=12;return [],w,[]
    handle=MonitoringSocket(socket_factory=lambda *a:raw,select_ready=late)
    context=RunContext(Endpoint('lab','10.42.0.9',22),11,event,clock)
    assert handle.connect(context)=='timeout';handle.close()
    cancelled=MonitoringSocket(socket_factory=lambda *a:(_ for _ in ()).throw(AssertionError('no socket')))
    event.set();assert cancelled.connect(context)=='cancelled';cancelled.close()
    assert raw.closed and raw.calls==1


def test_retirement_prevents_late_claim_and_does_not_release_other_owners(worker):
    f=worker;d=leader(f.s,'discovery');job=discovery_job(f.s)
    f.s.call('network_control.reserve_operation',o=uuid4(),i=d.id,ns='lab',ip='10.42.0.99',port=22,j=job)
    w=f.make();w.start();assert w.close()
    check=create(f.s)['id'];enable(f.s,check);due(f.s,check)
    with pytest.raises(Exception):w.controller.claim_monitoring(UUID(check))
    with f.s.pg.admin.connect() as c:
        assert sql(c,'SELECT status FROM network_control.operations').scalar_one()=='reserved'


def test_worker_identity_is_pinned_without_direct_system_function_grant(worker):
    f=worker
    with f.s.connect(WORKER) as c:
        receipt=sql(c,'SELECT network_control.storage_identity()').scalar_one()
        assert receipt['database']=='mon_disp_storage_test' and receipt['unsafe_role'] is False
        assert receipt['system_identifier']==f.s.pg.settings.values['database']['system_identifier']
        assert sql(c,"SELECT has_function_privilege(current_user,'pg_catalog.pg_control_system()','EXECUTE')").scalar_one() is False
    with f.s.connect('mon_test_runtime') as c:
        with pytest.raises(Exception,match='permission denied'):sql(c,'SELECT monitoring.scheduler_snapshot(:id)',id=uuid4())


def test_signal_flag_is_safe_even_while_controller_lock_is_held(worker):
    f=worker;check=create(f.s)['id'];enable(f.s,check);due(f.s,check);w=f.make();w.start()
    with w.controller._lock:w.signal_stop()  # No re-entry into this lock/Event.
    assert w.tick()==0 and not f.raws
    assert w.close()


def test_pinned_monitor_connection_uses_worker_only_and_rejects_wrong_sid(worker,tmp_path,monkeypatch):
    from installation.monitoring import MonitorSettings
    from installation import Refused
    f=worker;password=tmp_path/'worker_password';password.write_text('isolated_worker_credential');password.chmod(0o600)
    db=dict(f.s.pg.settings.values['database'])|dict(host='127.0.0.1')
    settings=MonitorSettings(dict(database=db,worker_role=WORKER,password_file=str(password)))
    # Real SQL over the verified disposable Unix socket; never use the URL's TCP
    # host. Config loading is tested separately with no connections.
    def engine(url,**options):
        assert url.username==WORKER and options['hide_parameters'] and not options['echo']
        return SimpleNamespace(connect=lambda:f.s.connect(WORKER),dispose=lambda:None)
    monkeypatch.setattr('installation.monitoring.create_engine',engine)
    with settings.connect() as c:assert sql(c,'SELECT current_user').scalar_one()==WORKER
    settings.values['database']['system_identifier']='123'
    with pytest.raises(Refused,match='MON_WRONG_DATABASE'):settings.connect()


def test_result_clock_uncertainty_blocks_further_scheduler_admissions(worker):
    f=worker;clock=SimpleNamespace(monotonic=time.monotonic,
        utcnow=lambda:datetime.now(timezone.utc)+timedelta(days=1))
    w=f.make(clock=clock);check=create(f.s)['id'];enable(f.s,check);due(f.s,check);w.start()
    assert w.tick()==1;wait(tuple(w.futures),timeout=5)
    with pytest.raises(Blocked,match='MON_CLOCK_UNCERTAIN'):w.tick()
    assert w.state=='BLOCKED'
    with f.s.pg.admin.connect() as c:
        assert sql(c,'SELECT application_reason FROM monitoring.results').scalar_one()=='clock_uncertain'
        assert sql(c,'SELECT confirmed_state,failure_count,success_count FROM monitoring.states').one()==('unknown',0,0)
