"""Authenticated HTTP over disposable PostgreSQL Unix socket, no probes/workers."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime,timezone,timedelta
from types import SimpleNamespace
from uuid import UUID,uuid4
import json

import pytest
from sqlalchemy import create_engine,text,false
from sqlalchemy.engine import URL
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import NullPool

from test_monitoring_storage import pg,store,sql,WORKER,leader,claim
from test_discovery import prohibit_real_detection_sockets
from test_security_api import password_hash,csrf,ORIGIN
from app import create_app
from app.monitoring.api import etag


@pytest.fixture
def api(store,password_hash):
    engine=create_engine(URL.create('postgresql+psycopg',username='mon_test_runtime',host=str(store.pg.sock),database='mon_disp_storage_test'),poolclass=NullPool,hide_parameters=True)
    with store.pg.admin.begin() as c:
        sql(c,'TRUNCATE security.login_throttles')
        sql(c,'UPDATE security.local_users SET password_hash=:h WHERE id=:id',h=password_hash,id=store.actor)
        sql(c,"INSERT INTO security.global_role_grants VALUES(:id,:actor,'monitoring_reader','global',NULL,clock_timestamp())",id=uuid4(),actor=store.actor)
    sessions=sessionmaker(bind=engine,expire_on_commit=False)
    app=create_app('testing',inventory_session_factory=sessions,security_session_factory=sessions,
        security_config=dict(SECURITY_ENABLED=True,SECURITY_HTTPS_ORIGIN=ORIGIN,SECURITY_CSRF_KEY='isolated-monitoring-csrf-key-not-for-operation'))
    client=app.test_client();token=csrf(client)
    assert client.post('/api/v1/auth/login',base_url=ORIGIN,json=dict(login='isolated',password='offline-api-password'),headers={'Origin':ORIGIN,'X-CSRF-Token':token}).status_code==200
    def request(method,path='',body=None,**headers):
        h={'Origin':ORIGIN,'X-CSRF-Token':csrf(client)}|headers
        return client.open('/api/v1/inventory/resources/'+str(store.rid)+'/monitoring/checks'+path,base_url=ORIGIN,method=method,json=body,headers=h)
    yield SimpleNamespace(s=store,app=app,client=client,request=request,base='/api/v1/inventory/resources/'+str(store.rid)+'/monitoring/checks')
    engine.dispose()


def config(a):return dict(identifier_id=str(a.s.identifier),namespace='lab',port=22)

def create(a,**extra):
    response=a.request('POST',body=config(a)|extra,**{'Idempotency-Key':str(uuid4())})
    assert response.status_code==201,response.json
    return response.json


def command(a,c,action='enable',key=None,version=None,body=None):
    return a.request('PATCH' if action=='patch' else 'POST','/'+c['id']+('' if action=='patch' else '/'+action),body={} if body is None else body,
                     **{'Idempotency-Key':key or str(uuid4()),'If-Match':etag(c['id'],version or c['row_version'])})


def roles(a,*values):
    with a.s.pg.admin.begin() as c:
        sql(c,'DELETE FROM security.global_role_grants WHERE user_id=:a',a=a.s.actor)
        for value in values:sql(c,"INSERT INTO security.global_role_grants VALUES(:id,:a,:v,'global',NULL,clock_timestamp())",id=uuid4(),a=a.s.actor,v=value)


def audit_count(a):
    with a.s.pg.admin.connect() as c:return sql(c,"SELECT count(*) FROM audit.events WHERE action LIKE 'monitoring.check.%'").scalar_one()


def test_create_disabled_detail_etag_and_no_network_side_effect(api):
    a=api;c=create(a)
    assert c['enabled'] is False
    d=a.request('GET','/'+c['id']);assert d.status_code==200 and d.headers['ETag']==etag(c['id'],1)
    assert d.json['confirmed_state']=='unknown' and d.json['operational_condition']=='disabled'
    assert d.json['freshness']=='never_observed' and d.json['ipv4']=='10.42.0.9'
    assert a.request('GET').json['total']==1 and audit_count(a)==1
    with a.s.pg.admin.connect() as db:assert sql(db,'SELECT count(*) FROM network_control.instances').scalar_one()==0


def test_idempotency_partial_patch_replay_after_later_version(api):
    a=api;key=str(uuid4());payload=config(a)
    r=a.request('POST',body=payload,**{'Idempotency-Key':key});assert r.status_code==201
    again=a.request('POST',body=payload,**{'Idempotency-Key':key});assert again.json==r.json and audit_count(a)==1
    conflict=a.request('POST',body=payload|dict(port=443),**{'Idempotency-Key':key});assert conflict.status_code==409
    c=r.json;k=str(uuid4())
    patch=command(a,c,'patch',key=k,body=dict(port=443));assert patch.status_code==200
    changed=command(a,patch.json,'patch',body=dict(interval_seconds=30));assert changed.status_code==200
    replay=command(a,c,'patch',key=k,body=dict(port=443));assert replay.json==patch.json and replay.status_code==200
    assert audit_count(a)==3
    assert command(a,c,'patch',body=dict(port=22)).status_code==409


@pytest.mark.parametrize('role',['monitoring_reader','monitoring_editor','monitoring_operator'])
def test_roles_do_not_inherit_each_other(api,role):
    a=api;c=create(a);roles(a,'inventory_editor',role)
    assert a.request('GET').status_code==(200 if role=='monitoring_reader' else 403)
    assert a.request('POST',body=config(a),**{'Idempotency-Key':str(uuid4())}).status_code==(201 if role=='monitoring_editor' else 403)
    response=command(a,c)
    assert response.status_code==(200 if role=='monitoring_operator' else 403)
    if role=='monitoring_operator':assert set(response.json)=={'id','row_version','revision','enabled'}


def test_inventory_intersection_no_inventory_and_hidden_scope(api,monkeypatch):
    a=api;roles(a,'monitoring_reader','monitoring_editor','monitoring_operator')
    assert a.request('GET').status_code==403
    assert a.request('POST',body=config(a),**{'Idempotency-Key':str(uuid4())}).status_code==403
    roles(a,'inventory_editor','monitoring_reader','monitoring_editor')
    access=a.app.extensions['inventory'].access
    monkeypatch.setattr(access,'read_scope',lambda _:false())
    monkeypatch.setattr(access,'update_scope',lambda _:false())
    assert a.request('GET').status_code==404
    assert a.request('POST',body=config(a),**{'Idempotency-Key':str(uuid4())}).status_code==404
    assert audit_count(a)==0


def test_authentication_csrf_and_origin(api):
    a=api;anonymous=a.app.test_client()
    assert anonymous.get(a.base,base_url=ORIGIN).status_code==401
    assert a.client.post(a.base,base_url=ORIGIN,json=config(a)).status_code==403
    assert a.client.post(a.base,base_url=ORIGIN,json=config(a),headers={'Origin':'https://wrong.test','X-CSRF-Token':csrf(a.client)}).status_code==403
    assert a.client.get(a.base,base_url='http://lab.test').status_code in (400,403)
    assert audit_count(a)==0


@pytest.mark.parametrize('value',[dict(port=True),dict(port=1.5),dict(interval_seconds=29),dict(timeout_ms=10001),dict(enabled=True),dict(actor='forged'),dict(namespace='Lab')])
def test_invalid_payload_has_no_effect(api,value):
    r=api.request('POST',body=config(api)|value,**{'Idempotency-Key':str(uuid4())})
    assert r.status_code==400 and audit_count(api)==0


@pytest.mark.parametrize('query',['?page=0','?per_page=101','?page=1&page=2','?unknown=x','?page=-1'])
def test_invalid_pagination(api,query):assert api.request('GET',query).status_code==400


def test_duplicates_large_body_media_and_headers(api):
    a=api;token=csrf(a.client);headers={'Origin':ORIGIN,'X-CSRF-Token':token,'Idempotency-Key':str(uuid4())}
    assert a.client.post(a.base,base_url=ORIGIN,data='{"port":22,"port":443}',content_type='application/json',headers=headers).status_code==400
    assert a.client.post(a.base,base_url=ORIGIN,data='x'*17000,content_type='application/json',headers=headers).status_code==413
    assert a.client.post(a.base,base_url=ORIGIN,data='{}',content_type='text/plain',headers=headers).status_code==415
    assert a.request('POST',body=config(a)).status_code==400
    c=create(a)
    assert a.request('POST','/'+c['id']+'/enable',body={},**{'Idempotency-Key':str(uuid4())}).status_code==400
    assert a.request('POST','/'+c['id']+'/probe',body={}).status_code==404


def test_enabled_cannot_edit_and_enable_does_not_execute(api):
    a=api;c=create(a);enabled=command(a,c);assert enabled.status_code==200
    assert command(a,enabled.json,'patch',body=dict(port=443)).status_code==409
    with a.s.pg.admin.connect() as db:
        assert sql(db,'SELECT count(*) FROM monitoring.runs').scalar_one()==0
        assert sql(db,'SELECT next_due_at>clock_timestamp() FROM monitoring.schedule').scalar_one()
        assert sql(db,'SELECT row_version FROM inventory.resources').scalar_one()==1
    assert a.request('GET','/'+c['id']).json['operational_condition']=='blocked_controller'


def test_closed_identifier_and_archived_resource(api):
    a=api;c=create(a);intent=uuid4()
    a.s.call('network_control.begin_identifier_close',id=a.s.identifier,a=a.s.actor,v=1,k=intent)
    a.s.call('network_control.finish_identifier_close',id=a.s.identifier,a=a.s.actor,v=1,k=intent)
    assert command(a,c).status_code==409
    with a.s.pg.admin.begin() as db:sql(db,"UPDATE inventory.resources SET administrative_state='archived' WHERE id=:id",id=a.s.rid)
    assert a.request('POST',body=config(a),**{'Idempotency-Key':str(uuid4())}).status_code==409


def test_resource_rearm_latch_survives_return_to_active(api):
    a=api;c=create(a);c=command(a,c).json
    with a.s.pg.admin.begin() as db:
        sql(db,"UPDATE inventory.resources SET administrative_state='maintenance' WHERE id=:id",id=a.s.rid)
        sql(db,"UPDATE inventory.resources SET administrative_state='active' WHERE id=:id",id=a.s.rid)
    d=a.request('GET','/'+c['id']).json
    assert d['operational_condition']=='blocked_resource' and d['blocked_reason']=='resource_rearm_required'
    assert command(a,d).status_code==200  # Noop enable does not rearm.
    assert a.request('GET','/'+c['id']).json['operational_condition']=='blocked_resource'
    disabled=command(a,d,'disable').json
    enabled=command(a,disabled).json
    assert enabled['enabled'] and a.request('GET','/'+c['id']).json['blocked_reason'] is None
    assert audit_count(a)==5


def test_audit_failure_rolls_back_receipts_and_configuration(api):
    a=api
    with a.s.pg.admin.begin() as db:sql(db,'REVOKE INSERT ON audit.events FROM livenet_network_functions')
    try:assert a.request('POST',body=config(a),**{'Idempotency-Key':str(uuid4())}).status_code in (403,503)
    finally:
        with a.s.pg.admin.begin() as db:sql(db,'GRANT INSERT ON audit.events TO livenet_network_functions')
    with a.s.pg.admin.connect() as db:
        assert sql(db,'SELECT count(*) FROM monitoring.checks').scalar_one()==0
        assert sql(db,'SELECT count(*) FROM monitoring.command_receipts').scalar_one()==0


def test_history_pagination_and_scope_parent_binding(api):
    a=api;c=create(a)
    for _ in range(2):create(a)
    assert a.request('GET','?per_page=1&page=2').json['total']==3
    for path in ('results','transitions'):
        response=a.request('GET','/'+c['id']+'/'+path+'?from=2026-01-01T00:00:00Z&to=2027-01-01T00:00:00Z')
        assert response.status_code==200 and response.json['items']==[]
        assert a.request('GET','/'+c['id']+'/'+path+'?from=2026-01-01').status_code==400
    assert a.request('GET','/'+str(uuid4())).status_code==404
    assert a.client.get(a.base.replace(str(a.s.rid),str(uuid4()))+'/'+c['id'],base_url=ORIGIN).status_code==404


def test_global_overview_uses_existing_results_and_inventory_scope(api, monkeypatch):
    a = api
    url = '/api/v1/monitoring/overview'

    def overview(query=''):
        response = a.client.get(url + query, base_url=ORIGIN)
        assert response.status_code == 200, response.json
        return response.json

    assert a.app.test_client().get(url, base_url=ORIGIN).status_code == 401
    assert overview()['service']['state'] == 'inactive'
    with a.s.connect() as other_role:
        assert sql(other_role, 'SELECT pg_try_advisory_lock(701030114)').scalar_one()
        assert overview()['service']['state'] == 'inactive'
    available = create(a)
    failing = create(a, port=443)
    disabled = create(a)
    for check in (available, failing):
        assert command(a, check).status_code == 200

    def result(owner, check, code):
        _, run, op = claim(a.s, owner, UUID(check['id']))
        a.s.call('network_control.start_operation', op=op, i=owner.id, _role=WORKER)
        a.s.call('monitoring.complete_run', run=run, op=op, i=owner.id, r=uuid4(), code=code,
                 t=datetime.now(timezone.utc), duration=12, _role=WORKER)

    owner = leader(a.s)
    for code in ('refused', 'refused', 'refused', 'connected', 'connected'):
        result(owner, available, code)
    result(owner, failing, 'timeout')
    unconfirmed = overview()
    assert all(row['authorized'] is None for row in unconfirmed['items'])
    a.app.config['MONITORING_TARGETS'] = {UUID(available['id']): ('lab', '10.42.0.9', 22),
                                         UUID(disabled['id']): ('lab', '10.42.0.9', 22)}
    data = overview()
    assert data['service']['state'] == 'leader_present'
    assert data['summary'] == dict(total=3, enabled=2, disabled=1, connected=1, failed=1, no_results=1)
    assert overview('?per_page=1&page=2')['summary'] == data['summary']
    assert [event['after_state'] for event in data['events']] == ['up', 'down']
    rows = {row['id']: row for row in data['items']}
    assert rows[available['id']]['authorized'] is True
    assert rows[available['id']]['effective_state'] == 'up'
    assert rows[available['id']]['last_result']['duration_ms'] == 12
    assert rows[failing['id']]['enabled'] and rows[failing['id']]['authorized'] is False
    assert rows[disabled['id']]['authorized'] is True and rows[disabled['id']]['effective_state'] == 'disabled'
    owner.connection.close()
    assert overview()['service']['state'] == 'inactive'
    monkeypatch.setattr(a.app.extensions['inventory'].access, 'read_scope', lambda _: false())
    hidden = overview()
    assert hidden['total'] == 0 and hidden['items'] == [] and hidden['events'] == []
    assert hidden['summary'] == dict.fromkeys(data['summary'], 0)


def test_alerts_use_transitions_and_do_not_treat_missing_evidence_as_down(api, monkeypatch):
    a = api
    path = '/api/v1/monitoring/alerts'

    def read(**filters):
        response = a.client.get(path, base_url=ORIGIN, query_string=filters)
        assert response.status_code == 200, response.json
        return response.json

    assert a.app.test_client().get(path, base_url=ORIGIN).status_code == 401
    outage, old, missing, disabled = (create(a) for _ in range(4))
    for check in (outage, old, missing, disabled):
        assert command(a, check).status_code == 200
    owner = leader(a.s)

    def record(check, code):
        _, run, op = claim(a.s, owner, UUID(check['id']))
        a.s.call('network_control.start_operation', op=op, i=owner.id, _role=WORKER)
        a.s.call('monitoring.complete_run', run=run, op=op, i=owner.id, r=uuid4(), code=code,
                 t=datetime.now(timezone.utc), duration=1, _role=WORKER)

    for _ in range(4):
        record(outage, 'refused')
    for _ in range(3):
        record(disabled, 'refused')
    enabled = a.request('GET', '/' + disabled['id']).json
    assert command(a, enabled, 'disable').status_code == 200
    record(old, 'connected')
    with a.s.pg.admin.begin() as c:
        sql(c,"UPDATE monitoring.states SET last_eligible_completed_at=clock_timestamp()-interval '181 seconds' WHERE check_id=:id",id=old['id'])

    active = read()
    assert active['service']['state'] == 'leader_present'
    assert {p['check_id']:p['kind'] for p in active['problems']} == {
        outage['id']: 'outage', old['id']: 'stale', missing['id']: 'no_results',
    }
    # Four consecutive failures above produced only the initial transition.
    assert [e['check_id'] for e in active['events']].count(outage['id']) == 1
    assert active['total'] == 2   # The disabled check's historical outage remains.
    assert len(active['resources']) == 1 and active['resources'][0]['id'] == str(a.s.rid)

    owners = read(resource_id=str(uuid4()))
    assert owners['problems'] == [] and owners['events'] == [] and owners['total'] == 0
    assert a.client.get(path, base_url=ORIGIN, query_string={'kind':'invalid'}).status_code == 400
    assert a.client.get(path, base_url=ORIGIN, query_string={'resource_id':'invalid'}).status_code == 400

    for _ in range(3):
        record(outage, 'connected')
    recovered = read(resource_id=str(a.s.rid))
    assert [e['after_state'] for e in recovered['events']] == ['up','down','down']
    assert [e['occurred_at'] for e in recovered['events']] == sorted(
        (e['occurred_at'] for e in recovered['events']), reverse=True)
    recovery = recovered['events'][0]
    assert recovery['ipv4'] == '10.42.0.9' and recovery['port'] == 22
    assert read(kind='recovery', **{'from': recovery['occurred_at']})['events'] == [recovery]
    assert read(kind='recovery', to=recovery['occurred_at'])['events'] == []
    assert read(kind='outage', per_page=1, page=2)['total'] == 2

    # Fresh DOWN evidence is distinct from current availability when the worker stops.
    for _ in range(3):
        record(outage, 'timeout')
    owner.connection.close()
    stopped = read()
    assert stopped['service']['state'] == 'inactive'
    assert {p['kind'] for p in stopped['problems']} == {'stale','no_results'}
    assert stopped['events'][0]['after_state'] == 'down'
    monkeypatch.setattr(a.app.extensions['inventory'].access, 'read_scope', lambda _: false())
    hidden = read()
    assert hidden['resources'] == hidden['problems'] == hidden['events'] == []


def test_scope_is_rechecked_after_function_locks_parent(api,monkeypatch):
    from app.inventory.models import Resource
    import app.monitoring.api as module
    a=api;access=a.app.extensions['inventory'].access
    monkeypatch.setattr(access,'update_scope',lambda _:Resource.display_name!='scope-hidden')
    original=module.parent;calls=[]
    def race(session,rid,scope):
        row=original(session,rid,scope)
        calls.append(True)
        if len(calls)==1:
            with a.s.pg.admin.begin() as db:sql(db,"UPDATE inventory.resources SET display_name='scope-hidden' WHERE id=:id",id=rid)
        return row
    monkeypatch.setattr(module,'parent',race)
    response=a.request('POST',body=config(a),**{'Idempotency-Key':str(uuid4())})
    assert response.status_code==404
    with a.s.pg.admin.connect() as db:assert sql(db,'SELECT count(*) FROM monitoring.checks').scalar_one()==0
    assert audit_count(a)==0


def test_concurrent_http_idempotency_key_has_one_effect_and_audit(api):
    a=api;key=str(uuid4());token=csrf(a.client)
    # Independent clients share only the authenticated cookie, not ORM sessions.
    cookies=[cookie for cookie in a.client._cookies.values()]
    def submit(_):
        client=a.app.test_client()
        for cookie in cookies:client.set_cookie(cookie.key,cookie.value,domain=cookie.domain,secure=cookie.secure)
        return client.post(a.base,base_url=ORIGIN,json=config(a),headers={'Origin':ORIGIN,'X-CSRF-Token':token,'Idempotency-Key':key})
    with ThreadPoolExecutor(max_workers=3) as pool:responses=list(pool.map(submit,range(3)))
    assert [r.status_code for r in responses]==[201]*3
    assert len({r.json['id'] for r in responses})==1 and audit_count(a)==1


def test_lost_http_commit_response_reconciles_by_same_key_without_duplicate(api,monkeypatch):
    from sqlalchemy.engine import RootTransaction
    a=api;key=str(uuid4());commit=RootTransaction.commit;fired=[]
    # Install only when domain command is executed; auth/session COMMITs remain real.
    from sqlalchemy import event
    factory=a.app.extensions['inventory']._session_factory
    engine=factory.kw['bind']
    target=[None]
    def before(conn,cursor,statement,params,context,many):
        if 'monitoring.http_command' in statement and not fired:target[0]=conn._transaction
    def lost(tx):
        if tx is target[0] and not fired:
            commit(tx);fired.append(True);raise OSError('simulated missing COMMIT response')
        return commit(tx)
    monkeypatch.setattr(RootTransaction,'commit',lost)
    event.listen(engine,'before_cursor_execute',before)
    from sqlalchemy.exc import SAWarning
    try:
        with pytest.warns(SAWarning,match='transaction already deassociated'):
            r=a.request('POST',body=config(a),**{'Idempotency-Key':key})
    finally:event.remove(engine,'before_cursor_execute',before)
    assert r.status_code==503 and fired
    again=a.request('POST',body=config(a),**{'Idempotency-Key':key})
    assert again.status_code==201 and audit_count(a)==1


def test_state_history_freshness_and_get_does_not_write_domain(api):
    a=api;c=create(a);c=command(a,c).json;owner=leader(a.s)
    for _ in range(2):
        _,run,op=claim(a.s,owner,UUID(c['id']))
        a.s.call('network_control.start_operation',op=op,i=owner.id,_role=WORKER)
        a.s.call('monitoring.complete_run',run=run,op=op,i=owner.id,r=uuid4(),code='connected',t=datetime.now(timezone.utc),duration=1,_role=WORKER)
    d=a.request('GET','/'+c['id']).json
    assert d['confirmed_state']=='up' and d['effective_state']=='up' and d['freshness']=='fresh'
    assert d['last_result']['technical_code']=='connected'
    h=a.request('GET','/'+c['id']+'/results?per_page=1');assert h.status_code==200 and h.json['total']==2 and len(h.json['items'])==1
    assert a.request('GET','/'+c['id']+'/transitions').json['total']==1
    count=audit_count(a)
    with a.s.pg.admin.begin() as db:sql(db,"UPDATE monitoring.states SET last_eligible_completed_at=clock_timestamp()-interval '181 seconds'")
    stale=a.request('GET','/'+c['id']+'/state').json
    assert stale['confirmed_state']=='up' and stale['effective_state']=='stale'
    assert audit_count(a)==count
    with a.s.pg.admin.connect() as db:
        assert sql(db,'SELECT row_version FROM inventory.resources').scalar_one()==1
        assert sql(db,'SELECT count(*) FROM monitoring.transitions').scalar_one()==1


def test_worker_cannot_use_http_command_and_runtime_cannot_execute_probes(api):
    a=api
    with a.s.connect(WORKER) as db:
        with pytest.raises(Exception,match='permission denied'):sql(db,"SELECT monitoring.http_command(:r,NULL,:a,:k,'create',CAST(:b AS jsonb),NULL)",r=a.s.rid,a=a.s.actor,k=uuid4(),b=json.dumps(config(a)))
    with a.s.connect('mon_test_runtime') as db:
        with pytest.raises(Exception,match='permission denied'):sql(db,'SELECT monitoring.claim_occurrence(:r,:o,:i,:c)',r=uuid4(),o=uuid4(),i=uuid4(),c=uuid4())


def test_paused_controller_enable_is_unavailable_but_configuration_allowed(api):
    a=api;c=create(a)
    with a.s.pg.admin.begin() as db:sql(db,'UPDATE network_control.control SET paused=true')
    assert command(a,c).status_code==503
    assert command(a,c,'patch',body=dict(port=443)).status_code==200
    with a.s.pg.admin.connect() as db:assert sql(db,'SELECT count(*) FROM monitoring.runs').scalar_one()==0


def test_committed_command_replay_after_archive_preserves_original_receipt(api):
    a=api;key=str(uuid4());first=a.request('POST',body=config(a),**{'Idempotency-Key':key})
    with a.s.pg.admin.begin() as db:sql(db,"UPDATE inventory.resources SET administrative_state='archived' WHERE id=:id",id=a.s.rid)
    same=a.request('POST',body=config(a),**{'Idempotency-Key':key})
    assert same.status_code==201 and same.json==first.json and audit_count(a)==1
    assert a.request('POST',body=config(a),**{'Idempotency-Key':str(uuid4())}).status_code==409


def test_results_keep_endpoint_of_each_immutable_revision(api):
    a=api;c=command(a,create(a)).json;owner=leader(a.s)
    def result():
        _,run,op=claim(a.s,owner,UUID(c['id']))
        a.s.call('network_control.start_operation',op=op,i=owner.id,_role=WORKER)
        a.s.call('monitoring.complete_run',run=run,op=op,i=owner.id,r=uuid4(),code='connected',t=datetime.now(timezone.utc),duration=1,_role=WORKER)
    result();c=command(a,c,'disable').json
    c=command(a,c,'patch',body=dict(port=443)).json;c=command(a,c).json;result()
    history=a.request('GET','/'+c['id']+'/results')
    assert history.status_code==200
    assert [(r['revision'],r['namespace'],r['ipv4'],r['port']) for r in history.json['items']]==[(2,'lab','10.42.0.9',443),(1,'lab','10.42.0.9',22)]
