"""Real C-E journal/claims plus common PostgreSQL budget; no real TCP sockets."""
import errno
import json
from time import sleep
from concurrent.futures import ThreadPoolExecutor
from threading import Event, Lock, get_ident
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest
from sqlalchemy import create_engine, text, select, func
from sqlalchemy.engine import URL, RootTransaction
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import NullPool

from test_monitoring_storage import pg, store, sql, create, enable, leader, claim, WORKER
from test_discovery import policy, prohibit_real_detection_sockets
from app.discovery.controlled import ControlledWorker, ControlledProbe, DiscoverySocket, register_discovery_controller
from app.discovery.coordinator import Coordinator
from app.discovery.journal import Journal, JournalError
from app.discovery.service import Repository
from app.discovery.models import Job, Observation
from app.inventory.access import InventoryIdentity
from app.network_control.store import PostgresStore, CommitUncertain
from app.network_control.controller import Blocked


class RawSocket:
    def __init__(self, result=0, *, action=None, close_fails=False):
        self.result, self.action, self.close_fails = result, action, close_fails
        self.connects, self.closed = 0, False
    def setblocking(self,value):assert value is False
    def connect_ex(self,endpoint):
        assert not self.closed
        self.connects+=1
        if self.action:self.action(endpoint)
        return self.result
    def getsockopt(self,*args):return self.result
    def close(self):
        if self.close_fails:raise OSError('simulated close failure')
        self.closed=True


@pytest.fixture
def controlled(store,tmp_path):
    runtime=create_engine(URL.create('postgresql+psycopg',username='mon_test_runtime',host=str(store.pg.sock),database='mon_disp_storage_test'),poolclass=NullPool,hide_parameters=True,
                         connect_args={'options':'-c statement_timeout=5000 -c lock_timeout=1000'})
    repo=Repository(sessionmaker(bind=runtime,expire_on_commit=False));workers=[];sockets=[]
    def make(p=None,factory=None,*,host_id=None,select_ready=None):
        p=p or policy(network_namespace='lab')
        coord=Coordinator(repo,p,Journal(tmp_path/('journal'+str(len(workers))),'stage4'))
        st=PostgresStore(runtime.connect)
        def register(c):return register_discovery_controller(c,st,host_id or uuid4(),coord.journal.identity)
        def raw(*args):
            assert coord.journal.read('attempt')==coord.active_attempt
            assert coord.active_attempt is not None
            sock=RawSocket();sockets.append(sock);return sock
        w=ControlledWorker(repo,p,runtime.connect,coordinator=coord,controller_factory=register,
                           socket_factory=factory or raw,select_ready=select_ready)
        workers.append(w);return w
    yield SimpleNamespace(s=store,repo=repo,make=make,sockets=sockets,identity=InventoryIdentity(store.actor),runtime=runtime)
    for w in workers:w.close()
    runtime.dispose()


def submit(f,w,target='10.42.0.9/32'):
    return UUID(w.coordinator.submit(target,f.identity)['id'])


def test_worker_journal_before_each_tcp_and_one_reservation_per_port(controlled):
    f=controlled;w=f.make();w.acquire();identifier=submit(f,w)
    assert w.run_one()
    row=f.repo.job(identifier)
    assert row['status']=='completed' and row['processed']==1
    assert len(f.sockets)==2 and all(s.connects==1 and s.closed for s in f.sockets)
    with f.s.pg.admin.connect() as c:
        assert sql(c,'SELECT count(*) FROM network_control.operations').scalar_one()==2
        assert sql(c,"SELECT count(*) FROM network_control.operations WHERE closure_proof='socket_closed'").scalar_one()==2
    assert w.coordinator.journal.read('attempt') is None
    assert len(list(w.coordinator.journal.directory.glob('attempt-archived-*.json')))==1
    assert w.run_one() is False



def test_whole_network_completes_with_controlled_timeouts(controlled):
    f = controlled
    target = '10.42.0.0/24'
    p = policy(network_namespace='lab', network_ports={target: [22, 443]},
               max_targets=254, concurrency=3, target_timeout=.1, job_timeout=120)
    sockets = []

    def make_socket(*args):
        connection = RawSocket(result=errno.EINPROGRESS)
        sockets.append(connection)
        return connection

    def wait_without_response(read, write, exceptional, timeout):
        sleep(timeout)
        return [], [], []

    worker = f.make(p, make_socket, select_ready=wait_without_response)
    worker.acquire()
    identifier = UUID(worker.coordinator.submit(target, f.identity, network=target)['id'])
    assert worker.run_one()
    row = f.repo.job(identifier)
    assert (row['status'], row['processed'], row['total']) == ('completed', 254, 254)
    assert len(sockets) == 508 and all(sock.connects == 1 and sock.closed for sock in sockets)
    for observation in row['observations']:
        assert observation['outcome'] == 'no_response'
        assert [(port['port'], port['result']) for port in observation['evidence']['ports']] == [
            (22, 'timeout'), (443, 'timeout'),
        ]
    with f.s.pg.admin.connect() as connection:
        assert sql(connection, """
            SELECT count(*) FROM network_control.operations
            WHERE job_id=:job AND closure_proof='socket_closed'
        """, job=identifier).scalar_one() == 508


def test_explicit_three_ports_use_only_three_common_reservations(controlled):
    f=controlled
    global_ports=[22,80,443,445,3389,8006]
    with f.s.pg.admin.begin() as c:
        sql(c,'UPDATE network_control.control SET policy=CAST(:policy AS jsonb)',
            policy=json.dumps({'lab':dict(networks=['10.42.0.0/24'],ports=global_ports)}))
    calls=[]
    def factory(*args):return RawSocket(action=calls.append)
    p=policy(network_namespace='lab',ports=global_ports)
    w=f.make(p,factory);w.acquire()
    ident=UUID(w.coordinator.submit('10.42.0.9/32',f.identity,ports=[22,80,443])['id'])
    saved=f.repo.job(ident)['policy'];assert saved['ports']==[22,80,443] and saved['global_policy']==p.snapshot()
    assert w.run_one()
    assert calls==[('10.42.0.9',22),('10.42.0.9',80),('10.42.0.9',443)]
    row=f.repo.job(ident)
    assert row['status']=='completed' and row['processed']==1
    assert [r['port'] for r in row['observations'][0]['evidence']['ports']]==[22,80,443]
    with f.s.pg.admin.connect() as c:
        ops=list(sql(c,'SELECT host(target_ipv4),port,closure_proof FROM network_control.operations WHERE job_id=:job ORDER BY port',job=ident))
        assert ops==[('10.42.0.9',22,'socket_closed'),('10.42.0.9',80,'socket_closed'),('10.42.0.9',443,'socket_closed')]
        assert sql(c,"SELECT count(*) FROM network_control.operations WHERE status IN ('reserved','in_flight','uncertain')").scalar_one()==0
    assert w.coordinator.journal.read('attempt') is None and p.snapshot()['ports']==global_ports


def test_subset_still_interrupts_when_global_configuration_changes(controlled):
    f=controlled;w=f.make();w.acquire()
    ident=UUID(w.coordinator.submit('10.42.0.9/32',f.identity,ports=[22])['id'])
    w.policy=policy(network_namespace='lab',ports=[22])
    assert w.run_one()
    assert f.repo.job(ident)['status']=='interrupted' and not f.sockets


def test_effective_policy_tampering_does_not_probe_additional_ports(controlled):
    f=controlled;w=f.make();w.acquire()
    ident=UUID(w.coordinator.submit('10.42.0.9/32',f.identity,ports=[22])['id'])
    # Inject only after claim/confirmation to exercise the probe's durable hash
    # check rather than request validation.
    confirm=f.repo.confirm_running
    def changed(*args):
        confirm(*args)
        # The runtime cannot UPDATE policy. Inject corruption using only the
        # disposable cluster's admin, without changing runtime grants.
        with f.s.pg.admin.begin() as c:
            sql(c,"UPDATE discovery.jobs SET policy=jsonb_set(policy,'{ports}',CAST(:ports AS jsonb)) WHERE id=:id",ports=json.dumps([22,443]),id=ident)
    f.repo.confirm_running=changed
    with pytest.raises(Exception):w.run_one()
    assert w.coordinator.state=='BLOCKED' and not f.sockets


def test_subset_tampered_before_claim_cannot_expand_transient_permission(controlled):
    f=controlled;w=f.make();w.acquire()
    ident=UUID(w.coordinator.submit('10.42.0.9/32',f.identity,ports=[22])['id'])
    with f.s.pg.admin.begin() as c:
        sql(c,"UPDATE discovery.jobs SET policy=jsonb_set(policy,'{ports}',CAST(:ports AS jsonb)) WHERE id=:id",ports=json.dumps([22,443]),id=ident)
    with pytest.raises(JournalError,match='policy_authorization_changed'):w.run_one()
    assert not f.sockets and not w.coordinator.grants and not w.coordinator.grant_policies
    assert w.coordinator.state=='BLOCKED'


@pytest.mark.parametrize('missing',['namespace','controller'])
def test_no_namespace_or_controller_blocks_before_network(controlled,missing):
    f=controlled;p=policy() if missing=='namespace' else policy(network_namespace='lab')
    w=f.make(p)
    if missing=='controller':w.controller_factory=None
    with pytest.raises(JournalError):w.acquire()
    assert w.coordinator.state=='BLOCKED' and not f.sockets


@pytest.mark.parametrize('value',['','Lab',' lab','a/b',None,12])
def test_namespace_config_is_explicit_and_strict(value):
    with pytest.raises(ValueError):policy(network_namespace=value)


def test_old_policy_snapshot_preserved_without_inferred_namespace():
    assert 'network_namespace' not in policy().snapshot()
    assert policy(network_namespace='lab').snapshot()['network_namespace']=='lab'


def test_many_targets_concurrent_each_port_owns_reservation(controlled):
    f=controlled;w=f.make(policy(network_namespace='lab',concurrency=4));w.acquire();ident=submit(f,w,'10.42.0.20-10.42.0.25')
    assert w.run_one()
    row=f.repo.job(ident)
    assert row['processed']==6 and len(f.sockets)==12
    with f.s.pg.admin.connect() as c:
        assert sql(c,'SELECT count(*) FROM network_control.operations').scalar_one()==12
        assert sql(c,"SELECT count(*) FROM network_control.operations WHERE status IN ('reserved','in_flight','uncertain')").scalar_one()==0
    assert all(s.connects==1 and s.closed for s in f.sockets)


@pytest.mark.parametrize('phase',['reserve','T2','close'])
@pytest.mark.parametrize('committed',[False,True])
def test_common_commit_uncertain_never_retries_or_archives_ce_journal(controlled,monkeypatch,phase,committed):
    f=controlled;w=f.make(policy(network_namespace='lab',ports=[22],concurrency=1));w.acquire();ident=submit(f,w)
    st=w.network_controller.store;original=st.write;commit=RootTransaction.commit;injected=[False]
    def write(boundary,**params):
        if boundary!=phase or injected[0]:return original(boundary,**params)
        owner_thread=get_ident()
        def lost(tx):
            if get_ident()!=owner_thread:return commit(tx)
            injected[0]=True
            if committed:commit(tx)
            raise OSError('lost COMMIT response')
        with monkeypatch.context() as m:
            m.setattr(RootTransaction,'commit',lost)
            return original(boundary,**params)
    monkeypatch.setattr(st,'write',write)
    with pytest.raises(Exception):w.run_one()
    assert w.coordinator.state=='BLOCKED'
    assert sum(s.connects for s in f.sockets)==(1 if phase=='close' else 0)
    assert all(s.closed for s in f.sockets)
    assert w.coordinator.journal.read('attempt') is not None
    assert f.repo.job(ident)['observations']==[]
    with pytest.raises(Exception):w.run_one()
    assert sum(s.connects for s in f.sockets)==(1 if phase=='close' else 0)


def test_ce_journal_failure_prevents_common_reservation(controlled,monkeypatch):
    f=controlled;w=f.make();w.acquire();submit(f,w)
    original=w.coordinator.journal.write
    def fail(name,**fields):
        if name=='attempt':raise JournalError('journal_unavailable')
        return original(name,**fields)
    monkeypatch.setattr(w.coordinator.journal,'write',fail)
    with pytest.raises(JournalError):w.run_one()
    assert not f.sockets and w.coordinator.state=='BLOCKED'
    with f.s.pg.admin.connect() as c:assert sql(c,'SELECT count(*) FROM network_control.operations').scalar_one()==0


def test_ce_claim_confirmation_failure_prevents_common_reservation(controlled,monkeypatch):
    f=controlled;w=f.make();w.acquire();submit(f,w)
    monkeypatch.setattr(f.repo,'confirm_running',lambda *a: (_ for _ in ()).throw(RuntimeError('lost claim confirmation')))
    with pytest.raises(RuntimeError):w.run_one()
    assert not f.sockets and w.coordinator.journal.read('attempt') is not None
    with f.s.pg.admin.connect() as c:assert sql(c,'SELECT count(*) FROM network_control.operations').scalar_one()==0


def test_shared_budget_discovery_eight_plus_monitoring_two_never_exceeds_ten(controlled):
    f=controlled;m=leader(f.s)
    for port in (22,443):
        check=create(f.s,port=port)['id'];enable(f.s,check);claim(f.s,m,check)
    entered=Event();release=Event();lock=Lock();raws=[]
    def factory(*args):
        raw=RawSocket(errno.EINPROGRESS)
        raw.getsockopt=lambda *args:0
        with lock:
            raws.append(raw)
            if len(raws)==8:entered.set()
        return raw
    w=f.make(policy(network_namespace='lab',ports=[22],concurrency=8,
                    target_timeout=5,job_timeout=30),factory)
    w.acquire()
    def poll(r,wr,x,timeout):
        return ([],wr,[]) if release.wait(timeout) else ([],[],[])
    w.probe.select_ready=poll
    ident=submit(f,w,'10.42.0.20-10.42.0.28')
    from app.network_control.controller import Endpoint
    from app.discovery.controlled import _AttemptAuthority
    with ThreadPoolExecutor(max_workers=1) as pool:
        future=pool.submit(w.run_one)
        try:
            assert entered.wait(8)
            with f.s.pg.admin.connect() as c:
                assert sql(c,"SELECT count(*) FROM network_control.operations WHERE status IN ('reserved','in_flight','uncertain')").scalar_one()==10
            endpoint=Endpoint('lab','10.42.0.28',22)
            authority=_AttemptAuthority(w.coordinator,ident,endpoint,lambda:False,w.guard)
            assert w.network_controller.reserve_discovery(ident,endpoint,authority) is None
        finally:release.set()
        assert future.result(timeout=12)
    assert f.repo.job(ident)['status']=='completed' and len(raws)==9


def test_monitoring_endpoint_conflict_skips_port_without_blocking_discovery(controlled):
    f=controlled;m=leader(f.s);check=create(f.s)['id'];enable(f.s,check);claim(f.s,m,check)
    w=f.make(policy(network_namespace='lab',ports=[22]));w.acquire();ident=submit(f,w)
    assert w.run_one()
    assert w.coordinator.state=='READY' and not f.sockets
    obs, = f.repo.job(ident)['observations']
    assert obs['outcome']=='error'
    assert obs['evidence']['ports']==[dict(port=22,result='local_error',code='NETWORK_CAPACITY_UNAVAILABLE')]
    assert w.coordinator.journal.read('attempt') is None
    assert w.run_one() is False


def test_corrupt_journal_after_claim_prevents_network(controlled,monkeypatch):
    f=controlled;w=f.make();w.acquire();submit(f,w)
    original=f.repo.confirm_running
    def corrupt(*args):
        original(*args)
        (w.coordinator.journal.directory/'attempt.json').write_text('corrupt isolated fixture')
    monkeypatch.setattr(f.repo,'confirm_running',corrupt)
    with pytest.raises(JournalError):w.run_one()
    assert not f.sockets and w.coordinator.state=='BLOCKED'
    with f.s.pg.admin.connect() as c:assert sql(c,'SELECT count(*) FROM network_control.operations').scalar_one()==0


def test_old_queued_job_is_interrupted_without_new_grant_or_socket(controlled):
    f=controlled;p=policy(network_namespace='lab')
    old=f.repo.enqueue(p,'10.42.0.9/32',f.identity)
    w=f.make(p);w.acquire()
    assert w.coordinator.grants==set() and w.run_one() is False
    assert f.repo.job(UUID(old['id']))['status']=='interrupted' and not f.sockets


def test_row_inserted_without_authenticated_transient_grant_cannot_run(controlled):
    f=controlled;w=f.make();w.acquire()
    old=f.repo.enqueue(w.policy,'10.42.0.9/32',f.identity)
    with pytest.raises(Exception):w.run_one()
    assert w.coordinator.state=='BLOCKED' and not f.sockets
    assert f.repo.job(UUID(old['id']))['observations']==[]


def test_restart_does_not_replay_running_attempt(controlled,monkeypatch):
    f=controlled;w=f.make();w.acquire();ident=submit(f,w)
    monkeypatch.setattr(f.repo,'confirm_running',lambda *a: (_ for _ in ()).throw(RuntimeError('lost claim')))
    with pytest.raises(RuntimeError):w.run_one()
    directory=w.coordinator.journal.directory;w.close()
    new=f.make();new.coordinator.journal=Journal(directory,'stage4',alive=lambda _:False)
    with pytest.raises(JournalError):new.acquire()
    assert new.coordinator.state=='BLOCKED' and not f.sockets
    assert f.repo.job(ident)['status']=='running'


def test_leadership_fencing_between_t2_and_socket_prevents_connect(controlled,monkeypatch):
    f=controlled;w=f.make(policy(network_namespace='lab',ports=[22]));w.acquire();ident=submit(f,w)
    original=w.network_controller.store.write
    def lose(phase,**params):
        value=original(phase,**params)
        if phase=='T2':
            with w._guard_lock:
                w.leader_connection.execute(text('SELECT pg_advisory_unlock(701030113)'));w.leader_connection.rollback()
        return value
    monkeypatch.setattr(w.network_controller.store,'write',lose)
    with pytest.raises(Exception):w.run_one()
    assert not f.sockets and w.coordinator.state=='BLOCKED'
    assert f.repo.job(ident)['observations']==[]
    assert w.coordinator.journal.read('attempt') is not None


def test_failed_physical_close_preserves_reservation_and_journal(controlled):
    f=controlled;raw=RawSocket(close_fails=True)
    w=f.make(policy(network_namespace='lab',ports=[22]),lambda *args:raw);w.acquire();submit(f,w)
    with pytest.raises(JournalError):w.run_one()
    assert raw.connects==1 and not raw.closed
    op=w.network_controller.pending_operations()[0]
    with f.s.pg.admin.connect() as c:
        assert sql(c,'SELECT status FROM network_control.operations WHERE id=:id',id=op).scalar_one()=='uncertain'
    assert w.coordinator.journal.read('attempt') is not None
    raw.close_fails=False;w.network_controller.settle(op)
    assert raw.closed and raw.connects==1
    assert w.coordinator.state=='BLOCKED' and w.coordinator.journal.read('attempt') is not None


def test_absolute_deadline_nonblocking_poll_and_no_connect_retry(controlled):
    import time
    f=controlled;clock=SimpleNamespace(now=time.monotonic());clock.monotonic=lambda:clock.now
    w=f.make(policy(network_namespace='lab',ports=[22],target_timeout=.1),lambda *args:RawSocket(errno.EINPROGRESS));w.acquire()
    w.network_controller.clock=clock;waits=[]
    def poll(r,wr,x,timeout):
        waits.append(timeout);clock.now+=timeout
        return [],[],[]
    w.probe.select_ready=poll
    # Rebuild to observe the owned raw socket without any real descriptor.
    raw=RawSocket(errno.EINPROGRESS);w.probe.socket_factory=lambda *args:raw
    ident=submit(f,w);assert w.run_one()
    evidence=f.repo.job(ident)['observations'][0]['evidence']['ports']
    assert evidence[0]['result']=='timeout' and raw.connects==1 and raw.closed
    assert waits and sum(waits)<=.100001 and all(0<t<=.05 for t in waits)


def test_cooperative_stop_closes_before_terminal_job_and_archive(controlled):
    f=controlled;entered=Event();release=Event();raw=RawSocket(errno.EINPROGRESS)
    w=f.make(policy(network_namespace='lab',ports=[22]),lambda *args:raw);w.acquire()
    def poll(r,wr,x,timeout):
        entered.set();assert release.wait(5)
        return [],[],[]
    w.probe.select_ready=poll;ident=submit(f,w)
    with ThreadPoolExecutor(max_workers=1) as pool:
        future=pool.submit(w.run_one)
        try:
            assert entered.wait(5)
            w.stop.set();w.current_cancel.set()
        finally:release.set()
        assert future.result(timeout=8)
    assert raw.connects==1 and raw.closed
    assert f.repo.job(ident)['status']=='interrupted' and f.repo.job(ident)['observations']==[]
    assert w.coordinator.journal.read('attempt') is None


@pytest.mark.parametrize('number,expected',[(0,'responded'),(errno.ECONNREFUSED,'responded'),(errno.ENETUNREACH,'error')])
def test_discovery_evidence_semantics_are_preserved(controlled,number,expected):
    f=controlled;raw=RawSocket(number);w=f.make(policy(network_namespace='lab',ports=[22]),lambda *args:raw)
    w.acquire();ident=submit(f,w);assert w.run_one()
    assert f.repo.job(ident)['observations'][0]['outcome']==expected and raw.closed


def test_routes_select_controlled_only_explicitly(monkeypatch):
    from app import create_app
    from app.discovery.worker import Worker
    seen=[]
    monkeypatch.setattr(Worker,'start',lambda self:seen.append(type(self)))
    monkeypatch.setattr(ControlledWorker,'start',lambda self:seen.append(type(self)))
    legacy=create_app('testing',discovery_policy=policy(),discovery_leader_factory=lambda:None)
    controlled=create_app('testing',discovery_mode='controlled',discovery_policy=policy(network_namespace='lab'),
                          discovery_leader_factory=lambda:None,discovery_journal=object(),discovery_controller_factory=lambda _:None)
    blocked=create_app('testing',discovery_mode='blocked',discovery_policy=policy(network_namespace='lab'))
    assert seen==[Worker,ControlledWorker]
    assert blocked.extensions['discovery']['worker'] is None



def test_namespace_config_never_falls_back_to_legacy_probe(controlled):
    from app.discovery.worker import Worker
    f=controlled;p=policy(network_namespace='lab')
    coord=Coordinator(f.repo,p,None)
    called=[]
    legacy=Worker(f.repo,p,None,lambda *args:called.append(True),coordinator=coord)
    with pytest.raises(JournalError,match='network_control_required'):legacy.run_one()
    assert coord.state=='BLOCKED' and not called


def test_heartbeat_during_unpublished_t1_does_not_falsely_fence(controlled,monkeypatch):
    f=controlled;w=f.make();w.acquire();ident=submit(f,w)
    write=w.network_controller.store.write
    checked=[]
    def before_write(phase,**params):
        if phase=='reserve':
            w.guard()  # The local entry exists but no reservation is visible yet.
            checked.append(True)
        return write(phase,**params)
    monkeypatch.setattr(w.network_controller.store,'write',before_write)
    assert w.run_one() and len(checked)==2
    assert f.repo.job(ident)['status']=='completed' and w.coordinator.state=='READY'


def test_late_writable_event_is_timeout_not_positive_evidence(controlled):
    import time
    f=controlled;clock=SimpleNamespace(now=time.monotonic());clock.monotonic=lambda:clock.now
    raw=RawSocket(errno.EINPROGRESS);raw.getsockopt=lambda *args:0
    w=f.make(policy(network_namespace='lab',ports=[22],target_timeout=.1),lambda *args:raw);w.acquire()
    w.network_controller.clock=clock
    def late(r,wr,x,timeout):
        clock.now+=.2
        return [],wr,[]
    w.probe.select_ready=late;ident=submit(f,w)
    assert w.run_one()
    row=f.repo.job(ident)
    assert row['observations'][0]['outcome']=='no_response'
    assert row['observations'][0]['evidence']['ports'][0]['result']=='timeout'
    assert raw.closed and raw.connects==1
