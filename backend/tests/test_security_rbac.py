"""SEC-RBAC-01 uses disposable PostgreSQL/Unix sockets and real auth/transactions."""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4
import os

import pytest
from alembic import command
from sqlalchemy import create_engine,text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.engine import URL
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import NullPool

from app import create_app
from app.security.roles import ADMIN_ROLE,ROLES
from test_monitoring_storage import pg,store,sql,leader
from test_security_api import password_hash,csrf,ORIGIN
from test_discovery import prohibit_real_detection_sockets
from installation import STANDARD_ATTR
from installation.rbac_contract import RBAC_SELF_GRANT_REVISION
from installation.rbac_upgrade import upgrade
from installation.runner import locked,script_config,StandardScope


@pytest.fixture(scope='module')
def migrated(pg):
    with locked(pg.settings,'migrator') as (c,_):
        tx=c.begin();cfg=script_config('security')
        root=Path(__file__).resolve().parents[1]
        cfg.set_main_option('version_locations',str(root/'security_migrations/versions')+os.pathsep+str(root/'installation/security_versions'))
        cfg.attributes.update(connection=c,standard_chain='security')
        cfg.attributes[STANDARD_ATTR]=StandardScope(c,tx,pg.settings,'security')
        command.upgrade(cfg,'b12d01a7230');tx.commit()
    with pg.admin.connect() as c:
        assert sql(c,"SELECT version_num FROM public.alembic_security_version").scalar_one()=='b12d01a7230'
        assert sql(c,"SELECT count(*) FROM security.global_role_grants WHERE role='security_admin'").scalar_one()==0
        assert sql(c,'SHOW listen_addresses').scalar_one()==''
        assert sql(c,'SELECT (pg_control_system()).system_identifier::text').scalar_one()!='7705421224394444834'
    return pg


@pytest.fixture(scope='module')
def migrated_policy(migrated):
    signature = 'security.change_user_role(uuid,uuid,text,text,text)'
    metadata = "SELECT oid, proowner, proacl, prosecdef, proconfig FROM pg_proc WHERE oid=CAST(:signature AS regprocedure)"
    with migrated.admin.connect() as c:
        before = sql(c, metadata, signature=signature).one()
    settings = replace(migrated.settings, values=dict(migrated.settings.values, environment='DEV'))
    assert upgrade(settings)['revisions']['security'] == RBAC_SELF_GRANT_REVISION
    with migrated.admin.connect() as c:
        assert sql(c, metadata, signature=signature).one() == before
    return migrated


@pytest.fixture
def api(migrated_policy,store,password_hash):
    s=store;admin=uuid4()
    with s.pg.admin.begin() as c:
        sql(c,'TRUNCATE security.login_throttles')
        sql(c,'UPDATE security.local_users SET password_hash=:h WHERE id=:id',h=password_hash,id=s.actor)
        sql(c,'DELETE FROM security.global_role_grants WHERE user_id=:id',id=s.actor)
        for role in ('inventory_reader','inventory_editor','monitoring_reader'):
            sql(c,"INSERT INTO security.global_role_grants VALUES(:id,:u,:r,'global',NULL,clock_timestamp())",id=uuid4(),u=s.actor,r=role)
        sql(c,"INSERT INTO security.local_users VALUES(:id,'rbac-admin',:h,'active',clock_timestamp(),clock_timestamp())",id=admin,h=password_hash)
        sql(c,"INSERT INTO security.global_role_grants VALUES(:id,:u,'security_admin','global',NULL,clock_timestamp())",id=uuid4(),u=admin)
    engine=create_engine(URL.create('postgresql+psycopg',username='mon_test_runtime',host=str(s.pg.sock),database='mon_disp_storage_test'),poolclass=NullPool,hide_parameters=True)
    sessions=sessionmaker(bind=engine,expire_on_commit=False)
    app=create_app('testing',inventory_session_factory=sessions,security_session_factory=sessions,
        security_config=dict(SECURITY_ENABLED=True,SECURITY_HTTPS_ORIGIN=ORIGIN,SECURITY_CSRF_KEY='isolated-rbac-csrf-not-operational'))
    def login(name='rbac-admin'):
        client=app.test_client();token=csrf(client)
        response=client.post('/api/v1/auth/login',base_url=ORIGIN,json=dict(login=name,password='offline-api-password'),headers={'Origin':ORIGIN,'X-CSRF-Token':token})
        assert response.status_code==200,response.json
        return client
    client=login()
    def request(method='GET',target=None,role=None,etag=None,using=None,body=None,protect=True):
        cl=using or client;path='/api/v1/admin/users/'+str(target or s.actor)+'/roles'+('/'+role if role else '')
        headers={'Origin':ORIGIN}
        if protect and method!='GET':headers['X-CSRF-Token']=csrf(cl)
        if etag is not None:headers['If-Match']=etag
        return cl.open(path,method=method,base_url=ORIGIN,headers=headers,json=body)
    yield SimpleNamespace(s=s,admin=admin,app=app,client=client,login=login,request=request)
    engine.dispose()


def audit(a):
    with a.s.pg.admin.connect() as c:
        return list(sql(c,"SELECT action,actor_id,entity_id,changes FROM audit.events WHERE action IN ('security.role.granted','security.role.revoked') ORDER BY occurred_at").mappings())


def test_authorized_read_is_private_and_existing_roles_are_preserved(api):
    a=api;r=a.request();assert r.status_code==200
    assert r.json['roles']==['inventory_editor','inventory_reader','monitoring_reader']
    assert r.json['user_id']==str(a.s.actor) and len(r.json['revision'])==64
    assert set(r.json)=={'user_id','login','status','roles','revision'}
    assert 'no-store' in r.headers['Cache-Control'] and r.headers['ETag']
    assert not audit(a)


def test_authentication_authorization_and_no_admin_role_inheritance(api):
    a=api;anonymous=a.app.test_client();ordinary=a.login('isolated')
    for method in ('GET','PUT','DELETE'):
        assert a.request(method,role=None if method=='GET' else 'monitoring_editor',using=anonymous).status_code==401
        assert a.request(method,role=None if method=='GET' else 'monitoring_editor',using=ordinary).status_code==403
    assert not audit(a)
    # Admin has no implied Inventory powers either.
    assert a.client.get('/api/v1/inventory/resources',base_url=ORIGIN).status_code==403


def test_administration_operations_are_read_only_and_role_scoped(api, monkeypatch):
    from sqlalchemy.exc import SQLAlchemyError

    a = api
    url = '/api/v1/admin/operations'
    assert a.app.test_client().get(url, base_url=ORIGIN).status_code == 401
    assert a.login('isolated').get(url, base_url=ORIGIN).status_code == 403
    assert a.client.get(url+'?extra=unknown', base_url=ORIGIN).status_code == 400
    assert a.client.post(url, base_url=ORIGIN, headers={'Origin':ORIGIN,'X-CSRF-Token':csrf(a.client)}).status_code == 405
    target = uuid4()
    a.app.config.update(DEPLOYMENT_ENVIRONMENT='DEV', DEPLOYMENT_VERSION='711b41d',
                        MONITORING_TARGETS={target:('lab','10.42.0.9',443)},
                        SECRET_KEY='private-config-never-serialized')
    a.app.extensions['network_mode'] = 'controlled'
    coordinator = a.app.extensions['discovery']['coordinator']
    monkeypatch.setattr(coordinator, 'public', lambda:dict(state='READY',reason='/private/never-returned'))
    with a.s.pg.admin.begin() as c:
        sql(c,"INSERT INTO security.global_role_grants VALUES(:id,:u,'monitoring_editor','global',NULL,clock_timestamp())",
            id=uuid4(),u=a.s.actor)
    check = a.s.call('monitoring.create_check', c=uuid4(), r=a.s.rid, a=a.s.actor, k=uuid4(),
                     config='{"identifier_id":"'+str(a.s.identifier)+'","namespace":"lab","port":443}')
    response = a.client.get(url+'?page=1', base_url=ORIGIN)
    assert response.status_code == 200 and response.headers['Cache-Control']=='no-store'
    stopped = response.json
    assert stopped['https'] == 'reachable' and stopped['environment'] == 'DEV' and stopped['version'] == '711b41d'
    assert stopped['discovery'] == dict(mode='controlled',state='READY')
    assert stopped['monitoring']['state'] == 'inactive'
    assert stopped['monitoring_targets'] == [dict(check_id=str(target),namespace='lab',ipv4='10.42.0.9',port=443)]
    row, = stopped['checks']['items']
    assert row['id'] == check['id'] and row['port'] == 443 and row['enabled'] is False
    assert (row['interval_seconds'],row['timeout_ms']) == (60,3000)
    assert set(row) == {'id','resource_id','resource_name','ipv4','port','enabled','interval_seconds','timeout_ms'}
    assert 'private' not in response.get_data(as_text=True)
    assert a.client.get('/api/v1/monitoring/overview',base_url=ORIGIN).status_code==403
    owner = leader(a.s)
    assert a.client.get(url,base_url=ORIGIN).json['monitoring']['state']=='leader_present'
    owner.connection.close()

    def unavailable(_):
        raise SQLAlchemyError('private database error')

    monkeypatch.setattr('app.admin.service_status', unavailable)
    a.app.config.update(MONITORING_TARGETS=None, DEPLOYMENT_VERSION='/private/version-path')
    a.app.extensions['network_mode'] = 'legacy'
    monkeypatch.setattr(coordinator, 'public', lambda:dict(state='UNKNOWN'))
    response = a.client.get(url, base_url=ORIGIN)
    assert response.status_code == 200
    assert response.json['discovery'] == dict(mode='legacy',state='UNKNOWN')
    assert all(response.json[key] is None for key in ('monitoring','monitoring_targets','version','checks'))
    assert 'private' not in response.get_data(as_text=True)
    assert not audit(a)


def test_grant_revoke_existing_roles_and_live_auth_recognition(api):
    a=api;ordinary=a.login('isolated');etag=a.request().headers['ETag']
    first=a.request('PUT',role='monitoring_editor',etag=etag,body={});assert first.status_code==200
    second=a.request('PUT',role='monitoring_operator',etag=first.headers['ETag']);assert second.status_code==200
    assert set(second.json['roles'])=={'inventory_reader','inventory_editor','monitoring_reader','monitoring_editor','monitoring_operator'}
    assert ordinary.get('/api/v1/auth/me',base_url=ORIGIN).json['user']['roles']==second.json['roles']
    removed=a.request('DELETE',role='monitoring_editor',etag=second.headers['ETag']);assert removed.status_code==200
    assert set(removed.json['roles'])=={'inventory_reader','inventory_editor','monitoring_reader','monitoring_operator'}
    events=audit(a);assert [e['action'] for e in events]==['security.role.granted','security.role.granted','security.role.revoked']
    assert all(e['actor_id']==a.admin and e['changes']['user_id']==str(a.s.actor) for e in events)
    assert removed.json['audit_event_id']
    # Permission validation only: no Monitoring mutating request or check.
    with a.s.pg.admin.connect() as c:
        assert sql(c,'SELECT count(*) FROM monitoring.checks').scalar_one()==0
        assert sql(c,'SELECT count(*) FROM network_control.instances').scalar_one()==0


def test_repeating_existing_grant_or_absent_revoke_is_audited_once(api):
    a=api;r=a.request();same=a.request('PUT',role='inventory_reader',etag=r.headers['ETag'])
    assert same.status_code==200 and not same.json['changed'] and same.json['audit_event_id'] is None
    assert same.headers['ETag']==r.headers['ETag'] and not audit(a)
    absent=a.request('DELETE',role='monitoring_operator',etag=same.headers['ETag'])
    assert absent.status_code==200 and not absent.json['changed'] and not audit(a)


@pytest.mark.parametrize('role',['superuser','made_up_role','monitoring_editor,security_admin'])
def test_unknown_roles_are_rejected(api,role):
    a=api;r=a.request('PUT',role=role,etag=a.request().headers['ETag'])
    assert r.status_code==400 and not audit(a)


def test_csrf_origin_and_https_are_preserved(api):
    a=api;path='/api/v1/admin/users/'+str(a.s.actor)+'/roles/monitoring_editor';etag=a.request().headers['ETag']
    assert a.request('PUT',role='monitoring_editor',etag=etag,protect=False).status_code==403
    token=csrf(a.client)
    assert a.client.put(path,base_url=ORIGIN,json={},headers={'Origin':'https://wrong.test','X-CSRF-Token':token,'If-Match':etag}).status_code==403
    assert a.client.get(path.rsplit('/',1)[0],base_url='http://lab.test').status_code in (400,403)
    assert not audit(a)


def test_versions_payload_limits_and_unknown_targets(api):
    a=api
    assert a.request('PUT',role='monitoring_editor').status_code==428
    assert a.request('GET',target=uuid4()).status_code==404
    assert a.request('GET',target='not-a-uuid').status_code==400
    r=a.request();bad=a.request('PUT',role='monitoring_editor',etag=r.headers['ETag'],body={'actor_id':str(a.admin)})
    assert bad.status_code==400 and not audit(a)
    changed=a.request('PUT',role='monitoring_editor',etag=r.headers['ETag']);assert changed.status_code==200
    stale=a.request('PUT',role='monitoring_operator',etag=r.headers['ETag']);assert stale.status_code==409
    assert len(audit(a))==1


def test_active_admin_can_self_grant_all_operational_roles_with_audit(api):
    a = api
    operational = ('inventory_reader', 'inventory_editor', 'monitoring_reader',
                   'monitoring_editor', 'monitoring_operator')
    ordinary_before = a.request().json
    current = a.request(target=a.admin)
    assert current.json['roles'] == [ADMIN_ROLE]
    for role in operational:
        current = a.request('PUT', target=a.admin, role=role, etag=current.headers['ETag'])
        assert current.status_code == 200 and current.json['changed']
    expected = set(operational) | {ADMIN_ROLE}
    assert set(current.json['roles']) == expected
    assert a.request().json == ordinary_before
    assert set(a.client.get('/api/v1/auth/me', base_url=ORIGIN).json['user']['roles']) == expected
    assert a.client.get('/api/v1/inventory/resources', base_url=ORIGIN).status_code == 200
    assert a.client.get('/api/v1/monitoring/overview', base_url=ORIGIN).status_code == 200
    events = audit(a)
    assert [event['changes']['role'] for event in events] == list(operational)
    assert all(event['action'] == 'security.role.granted' and event['actor_id'] == a.admin
               and event['changes']['user_id'] == str(a.admin) for event in events)


@pytest.mark.parametrize('role', ['monitoring_editor', ADMIN_ROLE])
def test_ordinary_user_cannot_self_grant_through_api_or_sql(api, role):
    a = api
    before = a.request()
    response = a.request('PUT', target=a.s.actor, role=role, etag=before.headers['ETag'],
                         using=a.login('isolated'))
    assert response.status_code == 403
    with a.s.connect() as c, pytest.raises(DBAPIError, match='RBAC_FORBIDDEN'):
        sql(c, """SELECT security.change_user_role(:actor,:actor,:role,'grant',:revision)""",
            actor=a.s.actor, role=role, revision=before.json['revision'])
    assert a.request().json == before.json
    assert not audit(a)


def test_self_grant_of_existing_admin_role_is_noop_and_last_admin_is_protected(api):
    a = api
    current = a.request(target=a.admin)
    same = a.request('PUT', target=a.admin, role=ADMIN_ROLE, etag=current.headers['ETag'])
    assert same.status_code == 200 and not same.json['changed']
    last = a.request('DELETE', target=a.admin, role=ADMIN_ROLE, etag=current.headers['ETag'])
    assert last.status_code == 409 and last.json['error']['code'] == 'last_administrator'
    assert not audit(a)


def test_disabled_admin_does_not_satisfy_last_active_admin_rule(api):
    a=api;other=uuid4()
    with a.s.pg.admin.begin() as c:
        sql(c,"INSERT INTO security.local_users VALUES(:id,'disabled-admin','not-a-valid-password','disabled',clock_timestamp(),clock_timestamp())",id=other)
        sql(c,"INSERT INTO security.global_role_grants VALUES(:id,:u,'security_admin','global',NULL,clock_timestamp())",id=uuid4(),u=other)
    r=a.request('DELETE',target=a.admin,role='security_admin',etag=a.request(target=a.admin).headers['ETag'])
    assert r.status_code==409 and not audit(a)


def test_concurrent_writes_same_revision_cannot_lose_a_role(api):
    a=api;clients=[a.login(),a.login()];etag=a.request().headers['ETag']
    with ThreadPoolExecutor(max_workers=2) as pool:
        results=list(pool.map(lambda pair:a.request('PUT',role=pair[1],etag=etag,using=pair[0]),zip(clients,('monitoring_editor','monitoring_operator'))))
    assert sorted(r.status_code for r in results)==[200,409]
    assert len(audit(a))==1 and len(a.request().json['roles'])==4


def test_two_admins_concurrent_self_removal_leaves_one_active(api,password_hash):
    a=api;second=uuid4()
    with a.s.pg.admin.begin() as c:
        sql(c,"INSERT INTO security.local_users VALUES(:id,'second-admin',:h,'active',clock_timestamp(),clock_timestamp())",id=second,h=password_hash)
        sql(c,"INSERT INTO security.global_role_grants VALUES(:id,:u,'security_admin','global',NULL,clock_timestamp())",id=uuid4(),u=second)
    other=a.login('second-admin');work=[(a.admin,a.client,a.request(target=a.admin).headers['ETag']),(second,other,a.request(target=second,using=other).headers['ETag'])]
    with ThreadPoolExecutor(max_workers=2) as pool:
        results=list(pool.map(lambda x:a.request('DELETE',target=x[0],using=x[1],etag=x[2],role='security_admin'),work))
    assert sorted(r.status_code for r in results)==[200,409] and len(audit(a))==1
    with a.s.pg.admin.connect() as c:assert sql(c,"SELECT count(*) FROM security.local_users u JOIN security.global_role_grants g ON g.user_id=u.id WHERE u.status='active' AND g.role='security_admin'").scalar_one()==1


def test_authority_revoked_after_authentication_is_rechecked(api,monkeypatch):
    import app.security.rbac as module
    a=api;etag=a.request().headers['ETag'];original=module.caller
    def revoked():
        value=original()
        with a.s.pg.admin.begin() as c:sql(c,"DELETE FROM security.global_role_grants WHERE user_id=:u AND role='security_admin'",u=a.admin)
        return value
    monkeypatch.setattr(module,'caller',revoked)
    r=a.request('PUT',role='monitoring_editor',etag=etag)
    assert r.status_code==403 and not audit(a)


def test_audit_failure_rolls_back_role_and_revision(api):
    a=api;before=a.request()
    with a.s.pg.admin.begin() as c:sql(c,"ALTER TABLE audit.events ADD CONSTRAINT isolated_rbac_audit_failure CHECK(action NOT IN ('security.role.granted','security.role.revoked')) NOT VALID")
    try:
        r=a.request('PUT',role='monitoring_editor',etag=before.headers['ETag']);assert r.status_code==503
    finally:
        with a.s.pg.admin.begin() as c:sql(c,'ALTER TABLE audit.events DROP CONSTRAINT isolated_rbac_audit_failure')
    assert a.request().headers['ETag']==before.headers['ETag'] and not audit(a)


def test_runtime_has_only_bounded_execute_not_role_table_writes(api):
    a=api
    with a.s.connect('mon_test_runtime') as c:
        for privilege in ('INSERT','UPDATE','DELETE'):
            assert sql(c,"SELECT has_table_privilege(current_user,'security.global_role_grants',:p)",p=privilege).scalar_one() is False
        assert sql(c,"SELECT has_function_privilege(current_user,'security._rbac_view(uuid)','EXECUTE')").scalar_one() is False
        assert sql(c,"SELECT has_function_privilege(current_user,'security.change_user_role(uuid,uuid,text,text,text)','EXECUTE')").scalar_one() is True
    with a.s.pg.admin.connect() as c:
        assert sql(c,"SELECT count(*) FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace CROSS JOIN LATERAL aclexplode(p.proacl) a WHERE n.nspname='security' AND p.proname IN ('_rbac_view','read_user_roles','change_user_role') AND a.grantee=0 AND a.privilege_type='EXECUTE'").scalar_one()==0
        assert sql(c,"SELECT count(*) FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace WHERE n.nspname='security' AND p.proname IN ('_rbac_view','read_user_roles','change_user_role') AND p.prosecdef AND p.proconfig=ARRAY['search_path=pg_catalog']").scalar_one()==3


def test_rbac_revision_keeps_controlled_startup_compatible(api):
    from installation.network_runtime import select_mode,NetworkSettings,verify_contract
    from app.discovery.policy import Policy
    a=api;policy=Policy.from_mapping(dict(networks=['10.42.0.0/24'],ports=[22,443],max_targets=1,concurrency=3,target_timeout=1,job_timeout=30,max_jobs=1,network_namespace='lab'))
    assert select_mode(a.s.pg.settings,lambda:a.s.connect('mon_test_runtime'),policy,NetworkSettings('controlled',uuid4(),'lab'))==('controlled',True)
    with a.s.connect('mon_test_runtime') as c:verify_contract(a.s.pg.settings,c)
    assert 'security_admin' in ROLES and ADMIN_ROLE=='security_admin'


def test_role_revision_detects_remove_and_regrant_aba(api):
    a=api;original=a.request();removed=a.request('DELETE',role='inventory_reader',etag=original.headers['ETag'])
    assert removed.status_code==200
    restored=a.request('PUT',role='inventory_reader',etag=removed.headers['ETag'])
    assert restored.status_code==200 and restored.json['roles']==original.json['roles']
    assert restored.headers['ETag']!=original.headers['ETag']
    stale=a.request('PUT',role='monitoring_editor',etag=original.headers['ETag'])
    assert stale.status_code==409 and len(audit(a))==2


def test_worker_accepts_only_explicitly_supported_additive_security_revision(api,tmp_path,monkeypatch):
    from installation.monitoring import MonitorSettings
    from installation.network_runtime import verify_contract
    from installation import Refused
    from test_monitoring_storage import WORKER
    a=api;password=tmp_path/'credential';password.write_text('isolated-only');password.chmod(0o600)
    db=dict(a.s.pg.settings.values['database'])|dict(host='127.0.0.1')
    settings=MonitorSettings(dict(database=db,worker_role=WORKER,password_file=str(password)))
    monkeypatch.setattr('installation.monitoring.create_engine',lambda *args,**kw:SimpleNamespace(connect=lambda:a.s.connect(WORKER),dispose=lambda:None))
    with settings.connect() as c:assert sql(c,'SELECT current_user').scalar_one()==WORKER
    with a.s.connect() as c:
        verify_contract(a.s.pg.settings, c)
    with a.s.pg.admin.begin() as c:sql(c,"UPDATE public.alembic_security_version SET version_num='unsupported_revision'")
    try:
        with pytest.raises(Refused,match='MON_SCHEMA_REQUIRED'):settings.connect()
        with a.s.connect() as c, pytest.raises(Refused, match='NETWORK_REVISIONS'):
            verify_contract(a.s.pg.settings, c)
    finally:
        with a.s.pg.admin.begin() as c:sql(c,"UPDATE public.alembic_security_version SET version_num=:revision", revision=RBAC_SELF_GRANT_REVISION)


def test_administration_unavailable_before_migration_denies_safely(api):
    a=api
    # Simulate incomplete preparation in THIS disposable database, without any
    # fallback table writes from the API.
    with a.s.pg.admin.begin() as c:
        sql(c,'REVOKE EXECUTE ON FUNCTION security.change_user_role(uuid,uuid,text,text,text) FROM mon_test_runtime')
    try:
        r=a.request('PUT',role='monitoring_editor',etag=a.request().headers['ETag'])
        assert r.status_code==503 and not audit(a)
    finally:
        with a.s.pg.admin.begin() as c:
            sql(c,'GRANT EXECUTE ON FUNCTION security.change_user_role(uuid,uuid,text,text,text) TO mon_test_runtime')
