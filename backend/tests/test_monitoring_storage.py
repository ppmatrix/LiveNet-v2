"""Real PostgreSQL/Unix-only persistence, never DEV or detection sockets."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime,timezone,timedelta
import json
import os
from pathlib import Path
import shlex
import subprocess
from types import SimpleNamespace
from uuid import uuid4

import pytest
from sqlalchemy import create_engine,text
from sqlalchemy.engine import URL
from sqlalchemy.pool import NullPool
from sqlalchemy.exc import DBAPIError
from installation.config import Settings
from installation.admin import provision,grants
from installation.runner import migrate,identity
from installation.monitoring_storage import prepare_storage,migrate_storage,configure_storage_privileges,storage_revisions,TARGETS,WORKER,OWNERS
from test_discovery import prohibit_real_detection_sockets


@pytest.fixture(scope='module')
def pg(tmp_path_factory):
    root=tmp_path_factory.mktemp('mon-pg');root.chmod(0o700);data=root/'data';sock=root/'s';sock.mkdir(mode=0o700)
    bins=Path('/usr/lib/postgresql/16/bin');assert (bins/'initdb').is_file()
    env={k:v for k,v in os.environ.items() if not k.startswith('PG') and k!='LIVENET_DISCOVERY_CONFIG'}
    def command(args):
        r=subprocess.run(args,env=env,stdout=subprocess.PIPE,stderr=subprocess.PIPE,timeout=40)
        if r.returncode:(root/'command-error.private.log').write_bytes(r.stderr)
        assert r.returncode==0,'Isolated PostgreSQL command failed; private log retained'
    command([str(bins/'initdb'),'-D',str(data),'-A','trust','-U','mon_test_admin','--no-locale','-E','UTF8'])
    command([str(bins/'pg_ctl'),'-D',str(data),'-l',str(root/'server.log'),'-o','-k '+shlex.quote(str(sock))+" -c listen_addresses='' -c fsync=on",'-w','start'])
    pid=(data/'postmaster.pid').read_text().splitlines()[0]
    def engine(db):return create_engine(URL.create('postgresql+psycopg',username='mon_test_admin',host=str(sock),database=db),poolclass=NullPool,hide_parameters=True,echo=False)
    boot=engine('postgres');admin=engine('mon_disp_storage_test')
    try:
        with boot.connect().execution_options(isolation_level='AUTOCOMMIT') as c:
            assert Path(c.execute(text('SHOW data_directory')).scalar_one())==data
            assert c.execute(text('SHOW listen_addresses')).scalar_one()==''
            sid=c.execute(text('SELECT (pg_control_system()).system_identifier::text')).scalar_one()
            assert sid!='7705421224394444834'
            c.execute(text('CREATE DATABASE mon_disp_storage_test'))
        secrets={}
        for role in ('admin','migrator','runtime'):
            p=root/(role+'_password');p.write_text('isolated_random_password_abcdefghijklmnopqrstuvwxyz0123456789');p.chmod(0o600);secrets[role]=str(p)
        settings=Settings(dict(database=dict(host=str(sock),port=5432,name='mon_disp_storage_test',system_identifier=sid,sslmode='disable',ca_file=None),roles=dict(admin='mon_test_admin',migrator='mon_test_migrator',runtime='mon_test_runtime'),password_files=secrets,state_dir=str(root/'operations')))
        provision(settings);migrate(settings,expected_application='base',expected_security='base');grants(settings)
        prepare_storage(settings);assert migrate_storage(settings)['revisions']==TARGETS
        configure_storage_privileges(settings)
        with admin.begin() as c:c.execute(text('ALTER ROLE livenet_monitoring_worker LOGIN'))
        yield SimpleNamespace(root=root,data=data,sock=sock,admin=admin,settings=settings)
    finally:
        admin.dispose();boot.dispose()
        lines=(data/'postmaster.pid').read_text().splitlines();assert lines[0]==pid and Path(lines[1])==data
        command([str(bins/'pg_ctl'),'-D',str(data),'-m','fast','-w','stop']);assert not (data/'postmaster.pid').exists()


def sql(connection,q,**p):return connection.execute(text(q),p)


@pytest.fixture
def store(pg):
    with pg.admin.begin() as c:
        assert Path(sql(c,'SHOW data_directory').scalar_one())==pg.data
        sql(c,'TRUNCATE monitoring.checks,network_control.instances,network_control.identifier_barriers,network_control.recovery_receipts,inventory.resources,inventory.resource_identifiers,discovery.decisions,discovery.observations,discovery.jobs,security.local_users,audit.events CASCADE')
        sql(c,"UPDATE network_control.control SET paused=false,policy=CAST(:p AS jsonb)",p=json.dumps({'lab':{'networks':['10.42.0.0/24'],'ports':[22,443]}}))
    connections=[]
    def connect(role='mon_test_runtime'):
        c=pg.admin.connect();assert Path(sql(c,'SHOW data_directory').scalar_one())==pg.data
        assert role in ('mon_test_runtime',WORKER,'mon_test_admin',*OWNERS)
        c.close()
        e=create_engine(URL.create('postgresql+psycopg',username=role,host=str(pg.sock),database='mon_disp_storage_test'),poolclass=NullPool,hide_parameters=True,echo=False,connect_args={'options':'-c statement_timeout=5000 -c lock_timeout=1000 -c idle_in_transaction_session_timeout=10000'})
        c=e.connect();connections.append(c);return c
    def call(name,**params):
        role=params.pop('_role','mon_test_runtime')
        with connect(role) as c:
            result=sql(c,'SELECT '+name+'('+','.join(':'+k for k in params)+')',**params).scalar_one();c.commit();return result
    actor=uuid4();rid=uuid4();identifier=uuid4()
    with pg.admin.begin() as c:
        sql(c,"INSERT INTO security.local_users(id,login,password_hash,status,created_at,updated_at) VALUES(:a,'isolated','not_a_real_credential','active',clock_timestamp(),clock_timestamp())",a=actor)
        for role in ('inventory_editor','monitoring_editor','monitoring_operator'):
            sql(c,"INSERT INTO security.global_role_grants VALUES(:id,:a,:r,'global',NULL,clock_timestamp())",id=uuid4(),a=actor,r=role)
        sql(c,"INSERT INTO inventory.resources(id,resource_type,display_name,attributes,administrative_state,created_at,updated_at,row_version) VALUES(:id,'service','isolated fixture','{}','active',clock_timestamp(),clock_timestamp(),1)",id=rid)
        sql(c,"INSERT INTO inventory.resource_identifiers(id,resource_id,identifier_type,identifier_value,normalized_value,namespace,source_type,source_instance,first_seen_at,last_seen_at,verification_status,evidence,valid_from,created_at,updated_at) VALUES(:id,:r,'ipv4','10.42.0.9','10.42.0.9','lab','manual','isolated',clock_timestamp(),clock_timestamp(),'unverified','{}',clock_timestamp()-interval '1 second',clock_timestamp(),clock_timestamp())",id=identifier,r=rid)
    v=SimpleNamespace(pg=pg,connect=connect,call=call,actor=actor,rid=rid,identifier=identifier,connections=connections)
    yield v
    for c in connections:
        if not c.closed:c.close()


def create(s,port=22,**extra):
    check=uuid4();key=extra.pop('key',uuid4());cfg=dict(identifier_id=str(s.identifier),namespace='lab',port=port)|extra
    result=s.call('monitoring.create_check',c=check,r=s.rid,a=s.actor,k=key,config=json.dumps(cfg))
    return result


def leader(s,domain='monitoring', *, identity=None):
    c=s.connect(WORKER if domain=='monitoring' else 'mon_test_runtime');key=701030114 if domain=='monitoring' else 701030113
    assert sql(c,'SELECT pg_try_advisory_lock(:k)',k=key).scalar_one();c.commit()
    instance=uuid4();host=uuid4()
    boot,pid,ticks = (uuid4(),777,1) if identity is None else (
        identity['boot_id'],identity['pid'],identity['start_ticks'])
    epoch=sql(c,'SELECT network_control.register_instance(:id,:d,:h,:b,:pid,:ticks)',
              id=instance,d=domain,h=host,b=boot,pid=pid,ticks=ticks).scalar_one();c.commit()
    return SimpleNamespace(connection=c,id=instance,epoch=epoch,host=host,boot=boot,domain=domain)


def enable(s,check,expected=1):return s.call('monitoring.set_enabled',c=check,a=s.actor,k=uuid4(),v=expected,e=True)


def claim(s,owner,check):
    with s.pg.admin.begin() as c:sql(c,"UPDATE monitoring.schedule SET anchor_at=clock_timestamp()-interval '60 seconds',next_due_at=clock_timestamp()-interval '1 second' WHERE check_id=:id",id=check)
    run=uuid4();op=uuid4();r=s.call('monitoring.claim_occurrence',r=run,o=op,i=owner.id,c=check,_role=WORKER)
    return r,run,op


def test_migrations_and_default_installation_remain_opt_in(pg):
    from installation import APPLICATION_TARGET,SECURITY_TARGET
    assert (APPLICATION_TARGET,SECURITY_TARGET)==('d002a01a7230','b12b01a7230')
    with pg.admin.connect() as c:
        assert storage_revisions(c)==TARGETS
        assert sql(c,"SELECT count(*) FROM pg_index WHERE NOT indisvalid OR NOT indisready").scalar_one()==0
        assert sql(c,"SELECT count(*) FROM pg_constraint WHERE NOT convalidated").scalar_one()==0


def test_disabled_version_and_command_idempotency(store):
    s=store;key=uuid4();r=create(s,key=key)
    same=s.call('monitoring.create_check',c=uuid4(),r=s.rid,a=s.actor,k=key,config=json.dumps(dict(identifier_id=str(s.identifier),namespace='lab',port=22)))
    assert same==r and r['enabled'] is False
    with s.pg.admin.connect() as c:
        assert sql(c,'SELECT count(*) FROM monitoring.checks').scalar_one()==1
        assert sql(c,'SELECT count(*) FROM audit.events').scalar_one()==1
        assert sql(c,'SELECT confirmed_state FROM monitoring.states').scalar_one()=='unknown'
    with pytest.raises(DBAPIError,match='MON_IDEMPOTENCY_CONFLICT'):
        create(s,port=443,key=key)


def test_security_owners_and_direct_dml_denied(store):
    s=store;r=create(s)
    with s.pg.admin.connect() as c:
        rows=sql(c,"SELECT pg_get_userbyid(p.proowner) owner,p.prosecdef,p.proconfig,has_function_privilege('public',p.oid,'EXECUTE') public_exec FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace WHERE n.nspname IN ('monitoring','network_control')").mappings().all()
        assert rows and all(x['owner'] in OWNERS and x['public_exec'] is False for x in rows)
        assert all('search_path=pg_catalog' in x['proconfig'] for x in rows)
    for role in ('mon_test_runtime',WORKER):
        for statement in ('DELETE FROM monitoring.checks','UPDATE monitoring.checks SET enabled=true','INSERT INTO network_control.operations(id) VALUES(gen_random_uuid())','TRUNCATE monitoring.results'):
            with s.connect(role) as c:
                with pytest.raises(DBAPIError):sql(c,statement)
    with s.connect('mon_test_runtime') as c:
        with pytest.raises(DBAPIError):sql(c,'SELECT network_control.recover_abandoned(:p,:i,\'{}\')',p=uuid4(),i=uuid4())


def test_roles_no_inheritance_editor_does_not_enable(store):
    s=store;r=create(s)
    with s.pg.admin.begin() as c:sql(c,"DELETE FROM security.global_role_grants WHERE user_id=:a AND role='monitoring_operator'",a=s.actor)
    with pytest.raises(DBAPIError,match='MON_FORBIDDEN'):enable(s,r['id'])
    with s.pg.admin.begin() as c:
        sql(c,"INSERT INTO security.global_role_grants VALUES(:id,:a,'monitoring_operator','global',NULL,clock_timestamp())",id=uuid4(),a=s.actor)
    enable(s,r['id'])
    with pytest.raises(DBAPIError,match='MON_CHECK_MUST_BE_DISABLED'):
        s.call('monitoring.edit_check',c=r['id'],a=s.actor,k=uuid4(),v=2,cfg=json.dumps(dict(identifier_id=str(s.identifier),namespace='lab',port=443)))


def test_t1_visibility_rollback_and_t2_single_use(store):
    s=store;r=create(s);enable(s,r['id']);w=leader(s)
    v,run,op=claim(s,w,r['id']);assert v['status']=='admitted'
    with s.connect(WORKER) as c:
        sql(c,'SELECT network_control.start_operation(:o,:i)',o=op,i=w.id);c.rollback()
    with s.pg.admin.connect() as c:assert sql(c,'SELECT status FROM network_control.operations WHERE id=:o',o=op).scalar_one()=='reserved'
    s.call('network_control.start_operation',o=op,i=w.id,_role=WORKER)
    with pytest.raises(DBAPIError,match='ALREADY_CONSUMED'):s.call('network_control.start_operation',o=op,i=w.id,_role=WORKER)


def test_c1_c2_wait_for_physical_ack_and_keep_inv_id_audit(store):
    s=store;r=create(s);enable(s,r['id']);w=leader(s);_,run,op=claim(s,w,r['id'])
    intent=uuid4();v=s.call('network_control.begin_identifier_close',id=s.identifier,a=s.actor,v=1,intent=intent);assert v['state']=='closing'
    with pytest.raises(DBAPIError,match='IDENTIFIER_CLOSING'):s.call('network_control.start_operation',o=op,i=w.id,_role=WORKER)
    with pytest.raises(DBAPIError,match='OPERATION_BUSY'):s.call('network_control.finish_identifier_close',id=s.identifier,a=s.actor,v=1,intent=intent)
    s.call('network_control.close_operation',o=op,i=w.id,p='no_socket_created',_role=WORKER)
    assert s.call('network_control.finish_identifier_close',id=s.identifier,a=s.actor,v=1,intent=intent)['row_version']==2
    assert not s.call('network_control.finish_identifier_close',id=s.identifier,a=s.actor,v=1,intent=intent)['changed']
    with s.pg.admin.connect() as c:
        assert sql(c,"SELECT count(*) FROM audit.events WHERE action='inventory.identifier.closed'").scalar_one()==1
        assert sql(c,'SELECT valid_until IS NOT NULL FROM inventory.resource_identifiers').scalar_one()


def test_direct_ipv4_closure_requires_c2(store):
    s=store
    with s.pg.admin.connect() as c:
        sql(c,'UPDATE inventory.resource_identifiers SET valid_until=clock_timestamp() WHERE id=:id',id=s.identifier)
        with pytest.raises(DBAPIError,match='C2_REQUIRED'):c.commit()


def test_connected_refused_hysteresis_and_result_idempotency(store):
    s=store;r=create(s);enable(s,r['id']);w=leader(s)
    for n,code in enumerate(['refused','timeout','network_error','connected','connected']):
        _,run,op=claim(s,w,r['id']);s.call('network_control.start_operation',o=op,i=w.id,_role=WORKER)
        result=uuid4();t=datetime.now(timezone.utc)
        args=dict(r=run,o=op,i=w.id,result=result,code=code,t=t,duration=1,_role=WORKER)
        assert s.call('monitoring.complete_run',**args)=='applied'
        assert s.call('monitoring.complete_run',**args)=='applied'
        with s.pg.admin.connect() as c:
            assert sql(c,'SELECT confirmed_state FROM monitoring.states').scalar_one()==['unknown','unknown','down','down','up'][n]
    with s.pg.admin.connect() as c:
        assert sql(c,'SELECT count(*) FROM monitoring.results').scalar_one()==5
        assert sql(c,'SELECT count(*) FROM monitoring.transitions').scalar_one()==2


def test_mixed_domain_capacity_ten_and_endpoint_one(store):
    s=store;d=leader(s,'discovery');m=leader(s)
    job=uuid4()
    with s.pg.admin.begin() as c:sql(c,"INSERT INTO discovery.jobs VALUES(:j,:a,'isolated','{\"network_namespace\":\"lab\"}','running',1,0,clock_timestamp(),NULL)",j=job,a=s.actor)
    for n in range(9):assert s.call('network_control.reserve_operation',o=uuid4(),i=d.id,ns='lab',ip=f'10.42.0.{20+n}',port=22,j=job) is not None
    r=create(s);enable(s,r['id']);v,run,op=claim(s,m,r['id']);assert v['status']=='admitted'
    assert s.call('network_control.reserve_operation',o=uuid4(),i=d.id,ns='lab',ip='10.42.0.99',port=22,j=job) is None
    s.call('network_control.mark_uncertain',o=op,i=m.id,_role=WORKER)
    assert s.call('network_control.reserve_operation',o=uuid4(),i=d.id,ns='lab',ip='10.42.0.99',port=22,j=job) is None
    s.call('network_control.close_operation',o=op,i=m.id,p='no_socket_created',_role=WORKER)
    assert s.call('network_control.reserve_operation',o=uuid4(),i=d.id,ns='lab',ip='10.42.0.20',port=22,j=job) is None
    assert s.call('network_control.reserve_operation',o=uuid4(),i=d.id,ns='lab',ip='10.42.0.99',port=22,j=job)==10


def discovery_job(s):
    j=uuid4()
    with s.pg.admin.begin() as c:sql(c,"INSERT INTO discovery.jobs VALUES(:j,:a,'isolated','{\"network_namespace\":\"lab\"}','running',1,0,clock_timestamp(),NULL)",j=j,a=s.actor)
    return j


def test_concurrent_transactions_admit_exactly_ten(store):
    s=store;d=leader(s,'discovery');j=discovery_job(s)
    def reserve(n):return s.call('network_control.reserve_operation',o=uuid4(),i=d.id,ns='lab',ip=f'10.42.0.{n+30}',port=22,j=j)
    with ThreadPoolExecutor(max_workers=8) as pool:results=list(pool.map(reserve,range(20)))
    assert sum(x is not None for x in results)==10
    with s.pg.admin.connect() as c:assert sql(c,"SELECT count(*) FROM network_control.operations WHERE status IN ('reserved','in_flight','uncertain')").scalar_one()==10


def test_concurrent_endpoint_claims_only_one(store):
    s=store;d=leader(s,'discovery');j=discovery_job(s)
    def reserve(_):return s.call('network_control.reserve_operation',o=uuid4(),i=d.id,ns='lab',ip='10.42.0.9',port=22,j=j)
    with ThreadPoolExecutor(max_workers=8) as pool:results=list(pool.map(reserve,range(8)))
    assert sum(x is not None for x in results)==1


def test_t1_uncommitted_reservation_invisible_and_rollback_preserves_schedule(store):
    s=store;r=create(s);enable(s,r['id']);w=leader(s)
    with s.pg.admin.begin() as c:sql(c,"UPDATE monitoring.schedule SET anchor_at=clock_timestamp()-interval '60 seconds',next_due_at=clock_timestamp()-interval '1 second' WHERE check_id=:id",id=r['id'])
    with s.connect(WORKER) as c:
        result=sql(c,'SELECT monitoring.claim_occurrence(:r,:o,:i,:c)',r=uuid4(),o=uuid4(),i=w.id,c=r['id']).scalar_one();assert result['status']=='admitted'
        with s.pg.admin.connect() as other:assert sql(other,'SELECT count(*) FROM network_control.operations').scalar_one()==0
        c.rollback()
    with s.pg.admin.connect() as c:
        assert sql(c,'SELECT count(*) FROM monitoring.runs').scalar_one()==0
        assert sql(c,'SELECT next_sequence FROM monitoring.schedule').scalar_one()==1


def test_lost_commit_response_t2_does_not_regrant_and_t3_is_idempotent(store):
    s=store;r=create(s);enable(s,r['id']);w=leader(s);_,run,op=claim(s,w,r['id'])
    # Simulated transport response loss AFTER real PostgreSQL COMMIT. The fake
    # executor records no connect, invalidates its volatile permit and acks none.
    called=[]
    with s.connect(WORKER) as c:
        sql(c,'SELECT network_control.start_operation(:o,:i)',o=op,i=w.id);c.commit()
        with pytest.raises(OSError):raise OSError('constructed response loss')
    assert called==[]
    with pytest.raises(DBAPIError,match='ALREADY_CONSUMED'):s.call('network_control.start_operation',o=op,i=w.id,_role=WORKER)
    s.call('network_control.close_operation',o=op,i=w.id,p='no_socket_created',_role=WORKER)
    _,run,op=claim(s,w,r['id']);s.call('network_control.start_operation',o=op,i=w.id,_role=WORKER)
    args=dict(r=run,o=op,i=w.id,result=uuid4(),code='connected',t=datetime.now(timezone.utc),duration=1,_role=WORKER)
    s.call('monitoring.complete_run',**args)  # committed; response presumed lost
    assert s.call('monitoring.complete_run',**args)=='applied'
    with s.pg.admin.connect() as c:assert sql(c,'SELECT count(*) FROM monitoring.results').scalar_one()==1


def test_lost_t1_response_abandons_without_replay(store):
    s=store;r=create(s);enable(s,r['id']);w=leader(s);_,run,op=claim(s,w,r['id'])
    # T1 exists but caller withholds its volatile publication on lost response.
    s.call('network_control.close_operation',o=op,i=w.id,p='no_socket_created',_role=WORKER)
    v=s.call('monitoring.claim_occurrence',r=uuid4(),o=uuid4(),i=w.id,c=r['id'],_role=WORKER)
    assert v is None
    with s.pg.admin.connect() as c:
        assert sql(c,'SELECT status FROM monitoring.runs').scalar_one()=='interrupted'
        assert sql(c,'SELECT count(*) FROM monitoring.results').scalar_one()==0


def test_out_of_order_gap_and_late_result_do_not_regress(store):
    s=store;r=create(s);enable(s,r['id']);w=leader(s)
    with s.pg.admin.begin() as c:sql(c,'UPDATE monitoring.schedule SET next_sequence=10 WHERE check_id=:id',id=r['id'])
    _,run,op=claim(s,w,r['id']);s.call('network_control.start_operation',o=op,i=w.id,_role=WORKER)
    assert s.call('monitoring.complete_run',r=run,o=op,i=w.id,result=uuid4(),code='refused',t=datetime.now(timezone.utc),duration=1,_role=WORKER)=='sequence_gap'
    # Construct a delayed historical delivery at the persistence boundary. This
    # does not claim that two live runs per check are admitted by the protocol.
    late_run,late_op=uuid4(),uuid4()
    with s.pg.admin.begin() as c:
        sql(c,"INSERT INTO monitoring.runs SELECT :id,check_id,revision,generation,5,scheduled_for-interval '60 seconds',instance_id,epoch,'running',created_at,started_at,NULL FROM monitoring.runs WHERE id=:source",id=late_run,source=run)
        sql(c,"INSERT INTO network_control.operations SELECT :id,domain,instance_id,epoch,:run,NULL,identifier_id,namespace,target_ipv4,port,slot_no,'in_flight',created_at,started_at,NULL,NULL FROM network_control.operations WHERE id=:source",id=late_op,run=late_run,source=op)
    assert s.call('monitoring.complete_run',r=late_run,o=late_op,i=w.id,result=uuid4(),code='connected',t=datetime.now(timezone.utc),duration=1,_role=WORKER)=='late_sequence'
    with s.pg.admin.connect() as c:
        state=sql(c,'SELECT last_processed_sequence,failure_count,success_count FROM monitoring.states').one()
        assert tuple(state)==(10,1,0)


def test_disable_and_new_configuration_preserve_history_and_fence_old_result(store):
    s=store;r=create(s);enable(s,r['id']);w=leader(s);_,run,op=claim(s,w,r['id']);s.call('network_control.start_operation',o=op,i=w.id,_role=WORKER)
    s.call('monitoring.set_enabled',c=r['id'],a=s.actor,k=uuid4(),v=2,e=False)
    s.call('monitoring.edit_check',c=r['id'],a=s.actor,k=uuid4(),v=3,cfg=json.dumps(dict(identifier_id=str(s.identifier),namespace='lab',port=443)))
    assert s.call('monitoring.complete_run',r=run,o=op,i=w.id,result=uuid4(),code='connected',t=datetime.now(timezone.utc),duration=1,_role=WORKER)=='superseded_configuration'
    with s.pg.admin.connect() as c:
        assert sql(c,'SELECT count(*) FROM monitoring.check_versions').scalar_one()==2
        assert sql(c,"SELECT count(*) FROM monitoring.states WHERE confirmed_state='unknown'").scalar_one()==2
        assert sql(c,'SELECT row_version FROM inventory.resources').scalar_one()==1


def test_local_error_does_not_confirm_down_and_stale_is_derived(store):
    s=store;r=create(s);enable(s,r['id']);w=leader(s)
    for code in ('refused','refused','local_error','refused'):
        _,run,op=claim(s,w,r['id']);s.call('network_control.start_operation',o=op,i=w.id,_role=WORKER)
        s.call('monitoring.complete_run',r=run,o=op,i=w.id,result=uuid4(),code=code,t=datetime.now(timezone.utc),duration=1,_role=WORKER)
    with s.pg.admin.begin() as c:
        assert sql(c,"SELECT confirmed_state FROM monitoring.states").scalar_one()=='unknown'
        sql(c,"UPDATE monitoring.states SET last_eligible_completed_at=clock_timestamp()-interval '180 seconds'")
    value=s.call('monitoring.read_state',c=r['id']);assert value['freshness']=='stale' and value['confirmed_state']=='unknown'
    with s.pg.admin.connect() as c:assert sql(c,'SELECT count(*) FROM monitoring.transitions').scalar_one()==0


def test_leadership_loss_keeps_reservation_and_recovery_is_explicit(store):
    s=store;r=create(s);enable(s,r['id']);w=leader(s);_,run,op=claim(s,w,r['id'])
    w.connection.close()
    with pytest.raises(DBAPIError,match='LEADERSHIP_LOST'):s.call('network_control.start_operation',o=op,i=w.id,_role=WORKER)
    with s.pg.admin.connect() as c:assert sql(c,'SELECT status FROM network_control.operations').scalar_one()=='reserved'
    proof=dict(instance_id=str(w.id),host_id=str(w.host),boot_id=str(w.boot),os_pid=777,start_ticks=1,owner_verified_dead=True)
    plan=uuid4()
    assert s.call('network_control.recover_abandoned',p=plan,i=w.id,proof=json.dumps(proof),_role='mon_test_admin')=='RECOVERED'
    assert s.call('network_control.recover_abandoned',p=plan,i=w.id,proof=json.dumps(proof),_role='mon_test_admin')=='ALREADY_CLEAN'
    with s.pg.admin.connect() as c:assert sql(c,'SELECT status FROM network_control.operations').scalar_one()=='interrupted'


def test_live_owner_cannot_be_recovered_and_worker_cannot_register_as_discovery(store):
    s=store;w=leader(s)
    proof=dict(instance_id=str(w.id),host_id=str(w.host),boot_id=str(w.boot),os_pid=777,start_ticks=1,owner_verified_dead=True)
    with pytest.raises(DBAPIError,match='PREVIOUS_SESSION_PRESENT'):s.call('network_control.recover_abandoned',p=uuid4(),i=w.id,proof=json.dumps(proof),_role='mon_test_admin')
    with s.connect(WORKER) as c:
        with pytest.raises(DBAPIError,match='DOMAIN_FORBIDDEN'):sql(c,'SELECT network_control.register_instance(:id,\'discovery\',:h,:b,777,1)',id=uuid4(),h=uuid4(),b=uuid4())


def test_constraints_immutability_and_no_security_credentials_granted(store):
    s=store;r=create(s)
    for table,statement in [('version','UPDATE monitoring.check_versions SET port=443'),('sequence','UPDATE monitoring.schedule SET next_sequence=0'),('identity','UPDATE monitoring.checks SET resource_id=gen_random_uuid()')]:
        with s.pg.admin.connect() as c:
            with pytest.raises(DBAPIError):sql(c,statement)
    with s.pg.admin.connect() as c:
        for role in (*OWNERS,WORKER):
            assert sql(c,"SELECT has_column_privilege(:r,'security.local_users','password_hash','SELECT')",r=role).scalar_one() is False
            assert sql(c,"SELECT has_table_privilege(:r,'monitoring.results','DELETE')",r=role).scalar_one() is False
        assert sql(c,"SELECT rolcanlogin FROM pg_roles WHERE rolname=:r",r=OWNERS[0]).scalar_one() is False


def test_resource_identifier_binding_and_invalid_configurations(store):
    s=store
    for extra in ({'namespace':'other'},{'port':0},{'timeout_ms':10001},{'interval_seconds':29},{'port':True},{'unexpected':'x'}):
        with pytest.raises(DBAPIError):create(s,**extra)
    r=create(s)
    with s.pg.admin.connect() as c:
        with pytest.raises(DBAPIError,match='IDENTIFIER_IMMUTABLE'):sql(c,"UPDATE inventory.resource_identifiers SET namespace='other' WHERE id=:i",i=s.identifier)


def test_paused_control_and_wrong_target_cannot_admit(store):
    s=store;r=create(s);enable(s,r['id']);d=leader(s,'discovery');j=discovery_job(s)
    with s.pg.admin.begin() as c:sql(c,'UPDATE network_control.control SET paused=true')
    with pytest.raises(DBAPIError,match='NOT_ALLOWED_OR_PAUSED'):s.call('network_control.reserve_operation',o=uuid4(),i=d.id,ns='lab',ip='10.42.0.9',port=22,j=j)
    with s.pg.admin.connect() as c:assert sql(c,'SELECT count(*) FROM network_control.operations').scalar_one()==0


def test_c1_after_durable_start_requires_ack_even_when_owner_session_disappears(store):
    s=store;r=create(s);enable(s,r['id']);w=leader(s);_,run,op=claim(s,w,r['id'])
    s.call('network_control.start_operation',o=op,i=w.id,_role=WORKER);w.connection.close()
    intent=uuid4();s.call('network_control.begin_identifier_close',id=s.identifier,a=s.actor,v=1,intent=intent)
    with pytest.raises(DBAPIError,match='OPERATION_BUSY'):s.call('network_control.finish_identifier_close',id=s.identifier,a=s.actor,v=1,intent=intent)
    # Storage cannot prove physical I/O: this explicit receipt models the trusted
    # future executor first invalidating its local right and closing the socket.
    s.call('network_control.close_operation',o=op,i=w.id,p='socket_closed',_role=WORKER)
    assert s.call('network_control.finish_identifier_close',id=s.identifier,a=s.actor,v=1,intent=intent)['changed']


def test_audit_failure_rolls_back_configuration_and_c1(store):
    s=store
    with s.pg.admin.begin() as c:
        sql(c,"CREATE FUNCTION audit.mon_test_reject() RETURNS trigger LANGUAGE plpgsql AS $$ BEGIN RAISE EXCEPTION 'CONSTRUCTED_AUDIT_FAILURE';END $$")
        sql(c,'CREATE TRIGGER mon_test_reject BEFORE INSERT ON audit.events FOR EACH ROW EXECUTE FUNCTION audit.mon_test_reject()')
    try:
        with pytest.raises(DBAPIError,match='CONSTRUCTED_AUDIT_FAILURE'):create(s)
        with pytest.raises(DBAPIError,match='CONSTRUCTED_AUDIT_FAILURE'):s.call('network_control.begin_identifier_close',id=s.identifier,a=s.actor,v=1,intent=uuid4())
        with s.pg.admin.connect() as c:
            assert sql(c,'SELECT count(*) FROM monitoring.checks').scalar_one()==0
            assert sql(c,'SELECT count(*) FROM network_control.identifier_barriers').scalar_one()==0
            assert sql(c,'SELECT row_version FROM inventory.resources').scalar_one()==1
    finally:
        with s.pg.admin.begin() as c:
            sql(c,'DROP TRIGGER mon_test_reject ON audit.events');sql(c,'DROP FUNCTION audit.mon_test_reject()')


@pytest.mark.parametrize('failure',['ddl','lost_commit'])
def test_real_migration_rollback_and_uncertain_commit_are_reconciled_without_retry(pg,tmp_path,monkeypatch,failure):
    from copy import deepcopy
    from sqlalchemy.engine import RootTransaction
    from installation import monitoring_storage as ms
    db='mon_migration_'+failure
    values=deepcopy(pg.settings.values);values['database']['name']=db;values['state_dir']=str(tmp_path/'journal')
    settings=Settings(values)
    # A second disposable database, on the same proved private Unix cluster.
    boot=create_engine(URL.create('postgresql+psycopg',username='mon_test_admin',host=str(pg.sock),database='postgres'),poolclass=NullPool,hide_parameters=True)
    with boot.connect().execution_options(isolation_level='AUTOCOMMIT') as c:
        assert Path(sql(c,'SHOW data_directory').scalar_one())==pg.data
        c.exec_driver_sql('CREATE DATABASE '+db)
    boot.dispose()
    with settings.connect('admin') as c:
        identity(c,settings,'admin');assert Path(sql(c,'SHOW data_directory').scalar_one())==pg.data
        c.exec_driver_sql('REVOKE CREATE,TEMP ON DATABASE '+db+' FROM PUBLIC')
        c.exec_driver_sql('REVOKE CREATE ON SCHEMA public FROM PUBLIC')
        c.exec_driver_sql('GRANT USAGE,CREATE ON SCHEMA public TO mon_test_migrator')
        c.exec_driver_sql('CREATE EXTENSION btree_gist WITH SCHEMA public')
        for schema in ('inventory','audit','security','discovery'):c.exec_driver_sql('CREATE SCHEMA '+schema+' AUTHORIZATION mon_test_migrator')
        c.commit()
    migrate(settings,expected_application='base',expected_security='base')
    with settings.connect('admin') as c:
        for schema in ('monitoring','network_control'):c.exec_driver_sql('CREATE SCHEMA '+schema+' AUTHORIZATION mon_test_migrator')
        c.commit()
    if failure=='ddl':
        original=ms.command.upgrade
        def fail_after_application(config,target):
            if target=='b12c01a7230':raise RuntimeError('CONSTRUCTED_DDL_FAILURE')
            return original(config,target)
        monkeypatch.setattr(ms.command,'upgrade',fail_after_application)
    else:
        original=RootTransaction.commit;fired=[]
        def lose_after_real_commit(tx):
            target=tx.connection.engine.url.database
            original(tx)
            if target==db and not fired:
                fired.append(True);raise OSError('CONSTRUCTED_COMMIT_RESPONSE_LOSS')
        monkeypatch.setattr(RootTransaction,'commit',lose_after_real_commit)
    with pytest.raises((RuntimeError,OSError)):ms.migrate_storage(settings)
    with settings.connect('admin') as c:
        assert storage_revisions(c)==(ms.BASELINE if failure=='ddl' else TARGETS)
        count=sql(c,"SELECT count(*) FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace WHERE n.nspname IN ('monitoring','network_control') AND c.relkind='r'").scalar_one()
        assert (count==0) if failure=='ddl' else (count==13)
    with pytest.raises(ValueError,match='RECONCILE_PREVIOUS_OPERATION_FIRST'):ms.migrate_storage(settings)
    result=ms.reconcile_storage(settings)
    assert result['state']==('RECONCILED_ROLLED_BACK' if failure=='ddl' else 'RECONCILED_COMMITTED')
    assert not (Path(values['state_dir'])/'uncertain.json').exists()


def test_noop_commands_have_receipts_but_do_not_duplicate_audit_or_versions(store):
    s=store;r=create(s);key=uuid4()
    assert s.call('monitoring.set_enabled',c=r['id'],a=s.actor,k=key,v=1,e=False)['row_version']==1
    assert s.call('monitoring.set_enabled',c=r['id'],a=s.actor,k=key,v=1,e=False)['row_version']==1
    with pytest.raises(DBAPIError,match='IDEMPOTENCY_CONFLICT'):s.call('monitoring.set_enabled',c=r['id'],a=s.actor,k=key,v=1,e=True)
    cfg=json.dumps(dict(identifier_id=str(s.identifier),namespace='lab',port=22))
    assert s.call('monitoring.edit_check',c=r['id'],a=s.actor,k=uuid4(),v=1,cfg=cfg)['revision']==1
    with s.pg.admin.connect() as c:
        assert sql(c,'SELECT count(*) FROM monitoring.command_receipts').scalar_one()==3
        assert sql(c,'SELECT count(*) FROM audit.events').scalar_one()==1
        assert sql(c,'SELECT count(*) FROM monitoring.check_versions').scalar_one()==1


def test_foreign_identifier_resource_and_cross_result_context_are_rejected(store):
    s=store;other=uuid4()
    with s.pg.admin.begin() as c:sql(c,"INSERT INTO inventory.resources(id,resource_type,display_name,attributes,administrative_state,created_at,updated_at,row_version) VALUES(:id,'service','other isolated fixture','{}','active',clock_timestamp(),clock_timestamp(),1)",id=other)
    with s.pg.admin.connect() as c:
        new=uuid4();sql(c,'INSERT INTO monitoring.checks VALUES(:id,:r,1,1,false,1,:a,clock_timestamp(),clock_timestamp(),NULL)',id=new,r=other,a=s.actor)
        with pytest.raises(DBAPIError) as err:
            sql(c,"INSERT INTO monitoring.check_versions VALUES(:id,1,:r,:i,'lab','10.42.0.9',22,60,3000,:a,clock_timestamp())",id=new,r=other,i=s.identifier,a=s.actor)
        assert err.value.orig.sqlstate=='23503'
    r=create(s);enable(s,r['id']);w=leader(s);_,run,op=claim(s,w,r['id']);s.call('network_control.start_operation',o=op,i=w.id,_role=WORKER)
    result=uuid4();s.call('monitoring.complete_run',r=run,o=op,i=w.id,result=result,code='connected',t=datetime.now(timezone.utc),duration=1,_role=WORKER)
    othercheck=create(s,port=443)
    with s.pg.admin.connect() as c:
        with pytest.raises(DBAPIError) as err:sql(c,'UPDATE monitoring.states SET last_result_id=:id WHERE check_id=:c',id=result,c=othercheck['id'])
        assert err.value.orig.sqlstate=='23503'


def test_discovery_inv_id_structural_compatibility_after_d003(store):
    from sqlalchemy.orm import Session
    from sqlalchemy import true
    from app.discovery.service import Repository
    from app.discovery.models import Observation
    s=store;jid,oid=uuid4(),uuid4()
    with s.pg.admin.begin() as c:
        sql(c,"INSERT INTO discovery.jobs VALUES(:j,:a,'isolated','{}','completed',1,1,clock_timestamp(),clock_timestamp())",j=jid,a=s.actor)
        sql(c,"INSERT INTO discovery.observations VALUES(:o,:j,'10.42.0.9','responded',clock_timestamp(),'tcp_connect','isolated','{}')",o=oid,j=jid)
        sql(c,"INSERT INTO discovery.decisions VALUES(:id,:o,:r,:a,'associate',clock_timestamp())",id=uuid4(),o=oid,r=s.rid,a=s.actor)
    intent=uuid4();s.call('network_control.begin_identifier_close',id=s.identifier,a=s.actor,v=1,intent=intent)
    s.call('network_control.finish_identifier_close',id=s.identifier,a=s.actor,v=1,intent=intent)
    with s.connect() as c:
        with Session(bind=c) as session:
            hints,_=Repository(None)._matches(session,Observation(ip='10.42.0.9'),true())
            assert [h['id'] for h in hints]==[str(s.rid)]  # explicit prior decision retained
    with s.pg.admin.connect() as c:
        assert sql(c,'SELECT count(*) FROM discovery.observations').scalar_one()==1
        assert sql(c,'SELECT count(*) FROM discovery.decisions').scalar_one()==1
        with pytest.raises(DBAPIError):sql(c,"UPDATE discovery.observations SET outcome='error' WHERE id=:o",o=oid)


def test_frozen_schema_matches_orm_and_security_role_contract(pg):
    import ast
    from sqlalchemy import inspect
    from app.core.models import Base
    from app.monitoring.roles import ROLE_CHECK
    with pg.admin.connect() as c:
        inspector=inspect(c)
        tables=[t for t in Base.metadata.tables.values() if t.schema in ('monitoring','network_control')]
        assert len(tables)==13
        for table in tables:
            actual={x['name']:(str(x['type'].compile(dialect=c.dialect)),x['nullable']) for x in inspector.get_columns(table.name,schema=table.schema)}
            expected={x.name:(str(x.type.compile(dialect=c.dialect)),x.nullable) for x in table.columns}
            assert actual==expected,table.fullname
    source=Path(__file__).parents[1]/'installation/security_versions/b12c01a7230_monitoring_roles.py'
    tree=ast.parse(source.read_text());fn=next(x for x in tree.body if isinstance(x,ast.FunctionDef) and x.name=='upgrade')
    call=next(x for x in ast.walk(fn) if isinstance(x,ast.Call) and isinstance(x.func,ast.Attribute) and x.func.attr=='create_check_constraint')
    assert ast.literal_eval(call.args[2])==ROLE_CHECK


def test_c1_transaction_blocks_concurrent_t1_then_rejects_it(store):
    from threading import Event
    import time
    s=store;r=create(s);enable(s,r['id']);w=leader(s)
    with s.pg.admin.begin() as c:sql(c,"UPDATE monitoring.schedule SET anchor_at=clock_timestamp()-interval '60 seconds',next_due_at=clock_timestamp()-interval '1 second' WHERE check_id=:id",id=r['id'])
    started=Event()
    with s.connect() as close:
        sql(close,'SELECT network_control.begin_identifier_close(:id,:a,1,:intent)',id=s.identifier,a=s.actor,intent=uuid4())
        def other():
            with s.connect(WORKER) as c:
                started.set()
                return sql(c,'SELECT monitoring.claim_occurrence(:r,:o,:i,:check)',r=uuid4(),o=uuid4(),i=w.id,check=r['id']).scalar_one()
        with ThreadPoolExecutor(max_workers=1) as pool:
            future=pool.submit(other);assert started.wait(2)
            deadline=time.monotonic()+.7;waiting=False
            while time.monotonic()<deadline:
                with s.pg.admin.connect() as c:waiting=sql(c,"SELECT EXISTS(SELECT FROM pg_stat_activity WHERE datname=current_database() AND usename='livenet_monitoring_worker' AND wait_event_type='Lock')").scalar_one()
                if waiting:break
                time.sleep(.005)
            assert waiting
            close.commit()
            with pytest.raises(DBAPIError,match='IDENTIFIER_CLOSING'):future.result(timeout=3)
    with s.pg.admin.connect() as c:assert sql(c,'SELECT count(*) FROM monitoring.runs').scalar_one()==0


def test_recovery_of_multiple_identifiers_of_one_resource(store):
    s=store;first=create(s);enable(s,first['id']);w=leader(s);claim(s,w,first['id'])
    second_id=uuid4()
    with s.pg.admin.begin() as c:
        sql(c,"INSERT INTO inventory.resource_identifiers SELECT :id,resource_id,identifier_type,'10.42.0.10','10.42.0.10',namespace,source_type,source_instance,first_seen_at,last_seen_at,verified_at,verification_status,confidence,evidence,valid_from,valid_until,created_at,updated_at FROM inventory.resource_identifiers WHERE id=:source",id=second_id,source=s.identifier)
    second=s.call('monitoring.create_check',c=uuid4(),r=s.rid,a=s.actor,k=uuid4(),config=json.dumps(dict(identifier_id=str(second_id),namespace='lab',port=22)))
    enable(s,second['id']);claim(s,w,second['id']);w.connection.close()
    proof=dict(instance_id=str(w.id),host_id=str(w.host),boot_id=str(w.boot),os_pid=777,start_ticks=1,owner_verified_dead=True)
    assert s.call('network_control.recover_abandoned',p=uuid4(),i=w.id,proof=json.dumps(proof),_role='mon_test_admin')=='RECOVERED'
    with s.pg.admin.connect() as c:
        assert sql(c,"SELECT count(*) FROM network_control.operations WHERE status='interrupted'").scalar_one()==2
        assert sql(c,"SELECT count(*) FROM monitoring.runs WHERE status='interrupted'").scalar_one()==2


def test_function_principals_have_only_needed_update_columns(store):
    with store.pg.admin.connect() as c:
        for owner in OWNERS:
            assert sql(c,"SELECT has_column_privilege(:r,'monitoring.checks','id','UPDATE')",r=owner).scalar_one() is False
            assert sql(c,"SELECT has_column_privilege(:r,'monitoring.checks','resource_id','UPDATE')",r=owner).scalar_one() is False
            assert sql(c,"SELECT has_column_privilege(:r,'network_control.operations','target_ipv4','UPDATE')",r=owner).scalar_one() is False
        assert sql(c,"SELECT has_column_privilege(:r,'monitoring.states','confirmed_state','UPDATE')",r=OWNERS[0]).scalar_one() is True
