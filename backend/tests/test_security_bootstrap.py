"""Offline bootstrap: real private PostgreSQL, no DEV and no detection sockets."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime,timedelta,timezone
import hashlib
import json
from pathlib import Path
from threading import Event
from types import SimpleNamespace
from uuid import uuid4
from copy import deepcopy

import pytest
from sqlalchemy import create_engine,text,event
from sqlalchemy.engine import URL,Engine,RootTransaction
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import NullPool
from sqlalchemy.exc import DBAPIError

from app import create_app
from app.security.service import verify_password
from installation import Refused
from installation.config import Settings
import installation.security_bootstrap as module
from test_security_rbac import migrated,pg,store
from test_security_api import csrf,ORIGIN
from test_discovery import prohibit_real_detection_sockets


def write(path,value):
    path.write_text(json.dumps(value,sort_keys=True,indent=2)+'\n');path.chmod(0o600)


@pytest.fixture
def boot(migrated,store,tmp_path,monkeypatch):
    tmp_path.chmod(0o700);s=store;original=Settings.connect
    base=deepcopy(s.pg.settings.values);base['database']=dict(base['database'],host='127.0.0.1')
    base.update(version=1,environment='DEV',state_dir=str(tmp_path/'state'),csrf_key_file=str(tmp_path/'csrf'),frontend_dist=str(tmp_path/'frontend'),
                https=dict(origin=ORIGIN,bind='127.0.0.1',port=8443,certificate=str(tmp_path/'cert'),key=str(tmp_path/'key')))
    config=tmp_path/'installation.json';write(config,base)
    now=datetime.now(timezone.utc)
    auth=dict(version=1,purpose=module.PURPOSE,operation_id=str(uuid4()),operation_reference='isolated/SEC-RBAC-03A',environment='DEV',
              database=base['database']['name'],system_identifier=base['database']['system_identifier'],admin_role=base['roles']['admin'],uid=__import__('os').getuid(),host=module.local_host(),
              config_sha256=hashlib.sha256(config.read_bytes()).hexdigest(),not_before=(now-timedelta(seconds=1)).isoformat(),expires_at=(now+timedelta(minutes=10)).isoformat())
    path=tmp_path/'authority.json';write(path,auth)
    connections=[]
    def connect(self,role):
        # Only transport is redirected. identity(), permissions, locks, hashes,
        # transactions and confirmation use real SQL on the pinned private SID.
        c=original(s.pg.settings,role)
        assert Path(c.execute(text('SHOW data_directory')).scalar_one())==s.pg.data
        c.rollback();connections.append(c);return c
    monkeypatch.setattr(Settings,'connect',connect)
    def refresh():
        write(config,base);auth['config_sha256']=hashlib.sha256(config.read_bytes()).hexdigest();write(path,auth)
    def run(**kw):return module.bootstrap(config,path,hashlib.sha256(path.read_bytes()).hexdigest(),**kw)
    yield SimpleNamespace(s=s,base=base,auth=auth,config=config,path=path,run=run,refresh=refresh,connections=connections,root=tmp_path)
    for c in connections:
        if not c.closed:c.close()


def counts(b):
    with b.s.pg.admin.connect() as c:
        return c.execute(text("SELECT (SELECT count(*) FROM security.local_users WHERE login='security-admin'),(SELECT count(*) FROM security.global_role_grants WHERE role='security_admin'),(SELECT count(*) FROM audit.events WHERE action='security.admin_bootstrap.completed')")).one()


def test_valid_bootstrap_login_audit_and_normal_admin_api(boot):
    b=boot;result=b.run();assert result['state']=='CONFIRMED' and result['roles']==['security_admin']
    assert counts(b)==(1,1,1)
    credential=json.loads(Path(result['credential_file']).read_text());pw=credential['password']
    assert Path(result['credential_file']).stat().st_mode&0o777==0o600
    assert Path(result['credential_file']).parent.stat().st_mode&0o777==0o700
    with b.s.pg.admin.connect() as c:
        hashed=c.execute(text("SELECT password_hash FROM security.local_users WHERE login='security-admin'")).scalar_one()
        assert verify_password(hashed,pw)
        roles=list(c.execute(text("SELECT role FROM security.global_role_grants WHERE user_id=CAST(:u AS uuid)"),dict(u=result['user_id'])).scalars());assert roles==['security_admin']
        events=list(c.execute(text("SELECT action,actor_type,actor_id,context FROM audit.events WHERE id IN (CAST(:a AS uuid),CAST(:b AS uuid),CAST(:c AS uuid)) ORDER BY action"),dict(zip(('a','b','c'),result['audit_event_ids']))).mappings())
        assert len(events)==3 and {e['action'] for e in events}=={'security.user.created','security.role.granted',module.SEAL}
        assert all(e['actor_type']=='installation_administrator' and e['actor_id'] is None and e['context']['principal']=='mon_test_admin' and e['context']['operation_id']==result['operation_id'] for e in events)
        assert c.execute(text('SELECT count(*) FROM monitoring.checks')).scalar_one()==0
    engine=create_engine(URL.create('postgresql+psycopg',username='mon_test_runtime',host=str(b.s.pg.sock),database='mon_disp_storage_test'),poolclass=NullPool,hide_parameters=True)
    sessions=sessionmaker(bind=engine,expire_on_commit=False)
    app=create_app('testing',inventory_session_factory=sessions,security_session_factory=sessions,security_config=dict(SECURITY_ENABLED=True,SECURITY_HTTPS_ORIGIN=ORIGIN,SECURITY_CSRF_KEY='isolated-bootstrap-csrf-key-only-for-tests'))
    cl=app.test_client()
    try:
        r=cl.post('/api/v1/auth/login',base_url=ORIGIN,json=dict(login='security-admin',password=pw),headers={'Origin':ORIGIN,'X-CSRF-Token':csrf(cl)})
        assert r.status_code==200 and r.json['user']['roles']==['security_admin']
        r=cl.get('/api/v1/admin/users/'+str(b.s.actor)+'/roles',base_url=ORIGIN);assert r.status_code==200
        assert cl.get('/api/v1/inventory/resources',base_url=ORIGIN).status_code==403
    finally:engine.dispose()
    assert not (Path(b.base['state_dir'])/'uncertain.json').exists()


def test_second_execution_and_restart_even_with_new_local_state_are_refused(boot):
    b=boot;b.run()
    with pytest.raises(Refused,match='BOOTSTRAP_ALREADY_COMPLETED'):b.run()
    b.base['state_dir']=str(b.root/'different-state');b.auth['operation_id']=str(uuid4());b.refresh()
    with pytest.raises(Refused,match='BOOTSTRAP_ALREADY_COMPLETED'):b.run()
    assert counts(b)==(1,1,1)


def test_seal_survives_role_removal_and_audit_cannot_be_deleted(boot):
    b=boot;b.run()
    with b.s.pg.admin.begin() as c:c.execute(text("DELETE FROM security.global_role_grants WHERE role='security_admin'"))
    with pytest.raises(Refused,match='BOOTSTRAP_ALREADY_COMPLETED'):b.run()
    with b.s.pg.admin.connect() as c:
        with pytest.raises(Exception):c.execute(text("DELETE FROM audit.events WHERE action='security.admin_bootstrap.completed'"))
    assert counts(b)==(1,0,1)


@pytest.mark.parametrize('kind',['administrator','username'])
def test_existing_authority_or_reserved_identity_blocks_without_credentials(boot,kind):
    b=boot
    with b.s.pg.admin.begin() as c:
        if kind=='administrator':
            c.execute(text("INSERT INTO security.global_role_grants VALUES(:id,:u,'security_admin','global',NULL,clock_timestamp())"),dict(id=uuid4(),u=b.s.actor))
        else:
            c.execute(text("INSERT INTO security.local_users VALUES(:id,'security-admin','not-a-real-password','disabled',clock_timestamp(),clock_timestamp())"),dict(id=uuid4()))
    with pytest.raises(Refused,match='BOOTSTRAP_ADMIN_ALREADY_EXISTS|BOOTSTRAP_USERNAME_EXISTS'):b.run()
    assert not list(b.root.rglob('credential.json'))


@pytest.mark.parametrize('wrong',['name','sid','principal'])
def test_database_sid_and_external_admin_identity_are_pinned(boot,wrong):
    b=boot
    if wrong=='name':b.base['database']['name']=b.auth['database']='wrong_database'
    elif wrong=='sid':b.base['database']['system_identifier']=b.auth['system_identifier']='12345'
    else:b.base['roles']['admin']=b.auth['admin_role']='not_the_authenticated_admin'
    b.refresh()
    with pytest.raises(Refused,match='WRONG_DATABASE|WRONG_SYSTEM_IDENTIFIER|WRONG_PRINCIPAL'):b.run()
    assert counts(b)==(0,0,0) and not list(b.root.rglob('credential.json'))


@pytest.mark.parametrize('wrong',['uid','host','digest','expired','mode'])
def test_operational_authority_is_required_before_connection(boot,wrong):
    b=boot
    if wrong=='uid':b.auth['uid']+=1;b.refresh()
    elif wrong=='host':b.auth['host']['hostname']='another-host';b.refresh()
    elif wrong=='expired':b.auth['expires_at']=(datetime.now(timezone.utc)-timedelta(seconds=1)).isoformat();b.refresh()
    elif wrong=='mode':b.path.chmod(0o644)
    previous=len(b.connections)
    with pytest.raises((Refused,ValueError)):
        if wrong=='digest':module.bootstrap(b.config,b.path,'0'*64)
        else:b.run()
    assert len(b.connections)==previous and counts(b)==(0,0,0)


def test_missing_database_power_cannot_use_application_runtime_as_authority(boot,monkeypatch):
    b=boot
    # Authentication principal and config agree, but runtime lacks seed powers.
    admin=b.base['roles']['admin'];runtime=b.base['roles']['runtime']
    b.base['roles']['admin'],b.base['roles']['runtime']=runtime,admin;b.auth['admin_role']=runtime;b.refresh()
    original=Settings.connect
    def actual_role(self,role):return b.s.connect(runtime if role=='admin' else admin)
    monkeypatch.setattr(Settings,'connect',actual_role)
    with pytest.raises((Refused,DBAPIError)):b.run()
    assert counts(b)==(0,0,0)


def test_concurrent_bootstrap_is_refused(boot,monkeypatch):
    b=boot;entered=Event();release=Event();original=module.credential
    def held(record):
        entered.set();assert release.wait(5);return original(record)
    monkeypatch.setattr(module,'credential',held)
    with ThreadPoolExecutor(max_workers=2) as pool:
        first=pool.submit(b.run);assert entered.wait(5)
        try:
            with pytest.raises(Refused,match='CONCURRENT_INSTALLATION'):b.run()
        finally:release.set()
        assert first.result(timeout=10)['state']=='CONFIRMED'
    assert counts(b)==(1,1,1)


def test_audit_failure_rolls_back_and_explicit_retry_is_safe(boot):
    b=boot
    with b.s.pg.admin.begin() as c:c.execute(text("ALTER TABLE audit.events ADD CONSTRAINT isolated_bootstrap_failure CHECK(action<>'security.admin_bootstrap.completed') NOT VALID"))
    try:
        with pytest.raises(Refused,match='BOOTSTRAP_ROLLED_BACK'):b.run()
    finally:
        with b.s.pg.admin.begin() as c:c.execute(text('ALTER TABLE audit.events DROP CONSTRAINT isolated_bootstrap_failure'))
    assert counts(b)==(0,0,0)
    assert b.run()['state']=='CONFIRMED' and counts(b)==(1,1,1)


@pytest.mark.parametrize('committed',[False,True])
def test_lost_commit_response_is_observed_without_repeating_insert(boot,monkeypatch,committed):
    b=boot;target=[None];fired=[];original=RootTransaction.commit
    def before(c,cursor,statement,params,context,many):
        if statement.startswith('INSERT INTO security.local_users') and not fired:target[0]=c.get_transaction()
    def lost(tx):
        if tx is target[0] and not fired:
            fired.append(True)
            if committed:original(tx)
            raise OSError('simulated lost commit response')
        return original(tx)
    event.listen(Engine,'before_cursor_execute',before);monkeypatch.setattr(RootTransaction,'commit',lost)
    try:
        if committed:assert b.run()['state']=='CONFIRMED'
        else:
            with pytest.raises(Refused,match='BOOTSTRAP_ROLLED_BACK'):b.run()
    finally:event.remove(Engine,'before_cursor_execute',before)
    assert fired and counts(b)==((1,1,1) if committed else (0,0,0))


@pytest.mark.parametrize('committed',[False,True])
def test_unknown_confirmation_requires_reconciliation_not_reexecution(boot,monkeypatch,committed):
    b=boot;original=module.independent
    monkeypatch.setattr(module,'independent',lambda *a,**k:(_ for _ in ()).throw(OSError('isolated confirmation unavailable')))
    if not committed:monkeypatch.setattr(module,'hash_password',lambda *a:(_ for _ in ()).throw(ValueError('isolated precommit failure')))
    with pytest.raises(Refused,match='BOOTSTRAP_RECOVERY_REQUIRED'):b.run()
    monkeypatch.setattr(module,'independent',original)
    with pytest.raises(Refused,match='BOOTSTRAP_RECOVERY_REQUIRED'):b.run()
    state=b.run(reconcile=True)['state']
    assert state==('RECONCILED_COMMITTED' if committed else 'RECONCILED_ROLLED_BACK')
    assert counts(b)==((1,1,1) if committed else (0,0,0))


def test_cli_does_not_print_password_hash_or_secret_in_journal_or_audit(boot,capsys):
    from installation.__main__ import main
    b=boot;args=['bootstrap-security-admin','--config',str(b.config),'--authority-file',str(b.path),'--authority-sha256',hashlib.sha256(b.path.read_bytes()).hexdigest(),'--confirm-first-security-admin']
    assert main(args)==0
    output=capsys.readouterr().out;result=json.loads(output)
    password=json.loads(Path(result['credential_file']).read_text())['password']
    with b.s.pg.admin.connect() as c:
        verifier=c.execute(text("SELECT password_hash FROM security.local_users WHERE login='security-admin'")).scalar_one()
        audit='\n'.join(c.execute(text('SELECT changes::text||context::text FROM audit.events')).scalars())
    metadata='\n'.join(p.read_text() for p in Path(b.base['state_dir']).rglob('*.json') if p.name!='credential.json')
    safe=all(secret not in output+metadata+audit for secret in (password,verifier))
    assert safe
    assert main(args)==78
    text_out=capsys.readouterr().out;assert json.loads(text_out)['code']=='BOOTSTRAP_ALREADY_COMPLETED'


def test_pending_commit_can_be_reconciled_under_renewed_authority(boot,monkeypatch):
    b=boot;original=module.independent
    monkeypatch.setattr(module,'independent',lambda *a,**k:(_ for _ in ()).throw(OSError('isolated observation failure')))
    with pytest.raises(Refused,match='BOOTSTRAP_RECOVERY_REQUIRED'):b.run()
    marker=Path(b.base['state_dir'])/'uncertain.json';before=json.loads(marker.read_text())
    now=datetime.now(timezone.utc);b.auth['not_before']=now.isoformat();b.auth['expires_at']=(now+timedelta(minutes=5)).isoformat();b.auth['operation_reference']='isolated/renewed-reconciliation';b.refresh()
    monkeypatch.setattr(module,'independent',original)
    result=b.run(reconcile=True);assert result['state']=='RECONCILED_COMMITTED'
    receipt=json.loads((Path(b.base['state_dir'])/(result['operation_id']+'.json')).read_text())
    assert receipt['authority_sha256']==before['authority_sha256'] and receipt['reconciliation_authority_sha256']!=before['authority_sha256']
    assert counts(b)==(1,1,1)


def test_concurrent_rbac_lock_prevents_bootstrap_before_credential_generation(boot):
    b=boot
    with b.s.pg.admin.begin() as c:
        c.execute(text("SELECT pg_advisory_xact_lock(hashtextextended('LiveNet/SEC-RBAC-01/administration',0))"))
        with pytest.raises(Refused,match='BOOTSTRAP_CONCURRENT_RBAC'):b.run()
    assert counts(b)==(0,0,0) and not list(b.root.rglob('credential.json'))


def test_disabled_security_administrator_still_blocks_bootstrap(boot):
    b=boot
    with b.s.pg.admin.begin() as c:
        c.execute(text("UPDATE security.local_users SET status='disabled' WHERE id=:u"),dict(u=b.s.actor))
        c.execute(text("INSERT INTO security.global_role_grants VALUES(:id,:u,'security_admin','global',NULL,clock_timestamp())"),dict(id=uuid4(),u=b.s.actor))
    with pytest.raises(Refused,match='BOOTSTRAP_ADMIN_ALREADY_EXISTS'):b.run()
    assert not list(b.root.rglob('credential.json'))


def test_prepared_intent_before_audit_context_is_safely_reconcilable(boot,monkeypatch):
    b=boot;original=module.independent
    monkeypatch.setattr(module,'hash_password',lambda *a:(_ for _ in ()).throw(ValueError('isolated precommit failure')))
    monkeypatch.setattr(module,'independent',lambda *a,**k:(_ for _ in ()).throw(OSError('isolated observation failure')))
    with pytest.raises(Refused,match='BOOTSTRAP_RECOVERY_REQUIRED'):b.run()
    marker=Path(b.base['state_dir'])/'uncertain.json';record=json.loads(marker.read_text())
    record.pop('audit_context');write(marker,record)  # crash window before PREPARED was persisted
    monkeypatch.setattr(module,'independent',original)
    assert b.run(reconcile=True)['state']=='RECONCILED_ROLLED_BACK'
    assert counts(b)==(0,0,0)
