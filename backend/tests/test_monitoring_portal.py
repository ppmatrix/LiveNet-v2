"""Portal authorization and the shared worker against disposable PostgreSQL."""
from concurrent.futures import ThreadPoolExecutor
import json
from uuid import UUID, uuid4

from app.monitoring.worker import Scheduler
from app.network_control.controller import Endpoint
from installation.monitoring_pilot import PilotStore
from installation.monitoring_portal import install_monitoring_portal
from test_discovery import prohibit_real_detection_sockets
from test_discovery_controlled import controlled
from test_monitoring_api import api, command, config, create, roles
from test_monitoring_pilot import pilot_profile
from test_monitoring_storage import WORKER, create as create_stored, enable, pg, sql, store
from test_monitoring_worker import Raw, due, finish
from test_security_api import password_hash


def test_portal_authorizes_exact_target_before_create_enable_and_simulated_tcp(api, controlled, pilot_profile):
    s = api.s
    original = {"lab": {"networks": ["10.42.0.0/24", "10.10.77.160/32"], "ports": [22, 443]},
                "$discovery_portal": {"lab": {"network_ports": {"10.42.0.0/24": [80]}}}}
    with s.pg.admin.begin() as c:
        sql(c, "UPDATE network_control.control SET policy=CAST(:policy AS jsonb)", policy=json.dumps(original))
        sql(c, "UPDATE inventory.resources SET display_name='eceng-final (teste)' WHERE id=:r", r=s.rid)
        resource, identifier = uuid4(), uuid4()
        sql(c, """INSERT INTO inventory.resources
          (id,resource_type,display_name,attributes,administrative_state,created_at,updated_at,row_version)
          VALUES(:id,'container','ecEng','{}','active',now(),now(),1)""", id=resource)
        sql(c, """INSERT INTO inventory.resource_identifiers
          (id,resource_id,identifier_type,identifier_value,normalized_value,namespace,source_type,
           first_seen_at,last_seen_at,verification_status,evidence,valid_from,created_at,updated_at)
          VALUES(:id,:r,'ipv4','10.10.77.160','10.10.77.160','lab','manual',
           now(),now(),'unverified','{}',now(),now(),now())""", id=identifier, r=resource)
    resource_id, identifier_id = s.rid, s.identifier
    s.rid, s.identifier = resource, identifier
    existing = create(api, port=443)
    command(api, existing)
    s.rid, s.identifier = resource_id, identifier_id
    api.app.config['MONITORING_TARGETS'] = {UUID(existing['id']): ('lab', '10.10.77.160', 443)}
    with s.pg.admin.connect() as c:
        before = sql(c, "SELECT * FROM monitoring.checks WHERE id=:id", id=existing['id']).one()
    assert install_monitoring_portal(s.pg.settings) == {'state': 'CONFIRMED'}
    assert install_monitoring_portal(s.pg.settings) == {'state': 'CONFIRMED'}

    target = '/target-authorization'
    payload = dict(identifier_id=str(s.identifier), port=22)
    query = target + f"?identifier_id={s.identifier}&port=22"
    assert api.request('GET', query).json == {
        "state": "authorization_required", "ipv4": "10.42.0.9", "namespace": "lab", "port": 22,
    }
    refused = api.request('POST', body=config(api), **{'Idempotency-Key': str(uuid4())})
    assert refused.status_code == 409 and refused.json['error']['code'] == 'target_authorization_required'
    assert api.request('POST', target, payload | {'port': 80}).json['error']['code'] == 'target_outside_scope'
    assert api.request('POST', target, payload | {'identifier_id': str(identifier)}).json['error']['code'] == 'invalid_target'
    allowed = ('inventory_editor', 'monitoring_reader', 'monitoring_editor', 'monitoring_operator')
    roles(api, *allowed[:-1])
    assert api.request('POST', target, payload).status_code == 403
    roles(api, 'inventory_reader', 'monitoring_reader')
    assert api.request('POST', target, payload).status_code == 403
    assert api.request('POST', body=config(api), **{'Idempotency-Key': str(uuid4())}).status_code == 403
    roles(api, *allowed)
    assert api.client.post(api.base + target, json=payload).status_code in (400, 403)

    with s.pg.admin.begin() as c:
        sql(c, "UPDATE network_control.control SET paused=true")
    assert api.request('GET', query).json['state'] == 'paused'
    assert api.request('POST', target, payload).json['error']['code'] == 'target_authorization_paused'
    with s.pg.admin.begin() as c:
        sql(c, "UPDATE network_control.control SET paused=false")

    assert api.request('POST', target, payload).json['state'] == 'authorized'
    assert api.request('POST', target, payload).json['state'] == 'authorized'
    assert api.request('GET', query).json['state'] == 'authorized'
    assert api.request('POST', body=config(api) | {'port': 443}, **{
        'Idempotency-Key': str(uuid4())}).json['error']['code'] == 'target_authorization_required'
    check = create(api)
    assert not check['enabled']
    with s.pg.admin.connect() as c:
        assert sql(c, 'SELECT count(*) FROM network_control.operations').scalar_one() == 0
        assert sql(c, 'SELECT next_due_at FROM monitoring.schedule WHERE check_id=:id', id=check['id']).scalar_one() is None
        policy = sql(c, 'SELECT policy FROM network_control.control').scalar_one()
        assert {k: v for k, v in policy.items() if k != '$monitoring_targets'} == original
        assert sql(c, "SELECT count(*) FROM audit.events WHERE action='monitoring.target.authorized'").scalar_one() == 1
        assert sql(c, "SELECT * FROM monitoring.checks WHERE id=:id", id=existing['id']).one() == before

    response = command(api, check)
    assert response.status_code == 200 and response.json['enabled'] is True
    # Even a check enabled through the old SQL path needs a permit from
    # either the legacy file or the exact portal authorization in the worker.
    unapproved = UUID(create_stored(s, port=443)['id'])
    enable(s, unapproved)
    for cid in (check['id'], existing['id'], unapproved):
        due(s, cid)
    host = uuid4()
    controlled.make(host_id=host).acquire()
    sockets = []

    def make_socket(*args):
        raw = Raw()
        sockets.append(raw)
        return raw

    storage = PilotStore(lambda: s.connect(WORKER),
                         {UUID(existing['id']): Endpoint('lab', '10.10.77.160', 443)}, host)
    worker = Scheduler(storage, host, socket_factory=make_socket, prepare_leader=storage.prepare_leader)
    worker.start()
    try:
        assert worker.controller.claim_monitoring(unapproved) is None
        assert worker.tick() == 2
        finish(worker)
        assert len(sockets) == 2 and all(raw.calls == 1 and raw.closed for raw in sockets)
    finally:
        assert worker.close()
    with s.pg.admin.connect() as c:
        assert set(sql(c, "SELECT host(target_ipv4),port,closure_proof FROM network_control.operations")) == {
            ('10.42.0.9', 22, 'socket_closed'),
            ('10.10.77.160', 443, 'socket_closed'),
        }


def test_add_enabled_is_atomic_and_retries_reuse_the_check(api, pilot_profile, monkeypatch):
    from app.monitoring import api as monitoring
    from test_security_api import ORIGIN, csrf

    s = api.s
    install_monitoring_portal(s.pg.settings)
    roles_all = ('inventory_editor','monitoring_reader','monitoring_editor','monitoring_operator')
    scope_url = '/api/v1/admin/monitoring-scope?namespace=lab'

    def add(activate, key=None, **changes):
        return api.request('POST','/add',config(api)|dict(activate=activate)|changes,
                           **{'Idempotency-Key':str(key or uuid4())})

    assert api.client.get(scope_url,base_url=ORIGIN).status_code == 403
    assert add(True, port=80).json['error']['code'] == 'target_outside_scope'
    permission = api.request('GET', f'/target-authorization?identifier_id={s.identifier}&port=80')
    assert permission.json['state'] == 'outside_scope' and permission.json['reason'] == 'port'
    roles(api,*roles_all[:-1])
    assert add(True).status_code == 403
    draft = add(False).json
    assert draft['enabled'] is False
    roles(api,*roles_all)

    original = monitoring.check_command
    def refuse_enable(*args, **kwargs):
        if args[5] == 'enable':
            raise monitoring.Problem(409,'version_conflict')
        return original(*args, **kwargs)

    request_id = uuid4()
    with monkeypatch.context() as fault:
        fault.setattr(monitoring,'check_command',refuse_enable)
        # Port 443 has no existing draft. Force failure after authorization and creation.
        failed = add(True,request_id,port=443)
        assert failed.status_code == 409 and failed.json['error']['code'] == 'version_conflict'
    with s.pg.admin.connect() as c:
        assert sql(c,'SELECT count(*) FROM monitoring.checks').scalar_one()==1
        assert sql(c,"SELECT NOT (policy ? '$monitoring_targets') FROM network_control.control").scalar_one()
        assert sql(c,"SELECT count(*) FROM audit.events WHERE action='monitoring.target.authorized'").scalar_one()==0

    session_cookie = api.client.get_cookie('__Host-livenet_session',domain='lab.test')
    assert session_cookie is not None

    def concurrent_add(key):
        client = api.app.test_client()
        client.set_cookie(session_cookie.key,session_cookie.value,domain=session_cookie.domain,secure=True)
        return client.post(api.base+'/add',base_url=ORIGIN,json=config(api)|dict(activate=True,port=443),
                           headers={'Origin':ORIGIN,'X-CSRF-Token':csrf(client),'Idempotency-Key':str(key)})

    with ThreadPoolExecutor(max_workers=2) as pool:
        replies = list(pool.map(concurrent_add,[request_id,uuid4()]))
    assert sorted(response.status_code for response in replies) == [200,201]
    first = next(response for response in replies if response.status_code==201)
    assert first.json['enabled'] is True
    assert {reply.json['id'] for reply in replies} == {first.json['id']}
    again = add(True,request_id,port=443)
    another_key = add(True,port=443)
    assert again.status_code == another_key.status_code == 200
    assert first.json['id'] == again.json['id'] == another_key.json['id']
    assert add(False,port=443).json['enabled'] is True
    assert add(True,port=443,interval_seconds=61).json['error']['code'] == 'check_already_configured'
    enabled_draft = add(True)
    assert enabled_draft.status_code == 200 and enabled_draft.json['id'] == draft['id']
    assert enabled_draft.json['enabled'] is True
    with s.pg.admin.connect() as c:
        assert sql(c,'SELECT count(*) FROM monitoring.checks').scalar_one()==2
        assert sql(c,'SELECT count(*) FROM network_control.operations').scalar_one()==0
        assert sql(c,"SELECT count(*) FROM audit.events WHERE action='monitoring.target.authorized'").scalar_one()==2


def test_new_resource_registers_ipv4_activates_and_reads_first_result(api, controlled, pilot_profile):
    from test_security_api import ORIGIN, csrf

    s = api.s
    install_monitoring_portal(s.pg.settings)
    with s.pg.admin.begin() as c:
        sql(c,'DELETE FROM inventory.resource_identifiers WHERE resource_id=:rid',rid=s.rid)
    path = f'/api/v1/inventory/resources/{s.rid}/identifiers'
    assert api.client.get(path,base_url=ORIGIN).json['items'] == []
    added = api.client.post(path,base_url=ORIGIN,
                           headers={'Origin':ORIGIN,'X-CSRF-Token':csrf(api.client)},
                           json={'identifier_value':'10.42.0.19','namespace':'lab','row_version':1,
                                 'confirm_shared':False,'conflict_revision':None})
    assert added.status_code == 201, added.json
    association = added.json['identifier']
    assert [row['id'] for row in api.client.get(path,base_url=ORIGIN).json['items']] == [association['id']]

    host = uuid4()
    controlled.make(host_id=host).acquire()
    raw = Raw()
    storage = PilotStore(lambda:s.connect(WORKER),{},host)
    worker = Scheduler(storage,host,socket_factory=lambda *_:raw,prepare_leader=storage.prepare_leader)
    worker.start()
    try:
        posted = api.request('POST','/add',dict(identifier_id=association['id'],namespace='lab',port=22,activate=True),
                             **{'Idempotency-Key':str(uuid4())})
        assert posted.status_code == 201 and posted.json['enabled'] is True
        check_id = posted.json['id']
        first = api.request('GET').json['items'][0]
        assert first['operational_condition'] == 'ready' and first['last_result'] is None
        assert raw.calls == 0
        due(s,check_id)
        assert worker.tick() == 1
        finish(worker)
        observed = api.request('GET').json['items'][0]
        assert observed['id'] == check_id and observed['last_result']['technical_code'] == 'connected'
        assert observed['last_result']['completed_at'] and raw.closed
    finally:
        assert worker.close()
