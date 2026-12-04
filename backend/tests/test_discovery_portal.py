"""Portal permissions and a complete simulated /24 on disposable PostgreSQL."""
import json
from uuid import uuid4

from installation.discovery_portal import install_discovery_portal, load_discovery_policy
from test_discovery import policy, prohibit_real_detection_sockets
from test_discovery_controlled import controlled
from test_monitoring_storage import create, enable, pg, sql, store
from test_security_api import csrf
from test_security_rbac import ORIGIN, api, migrated, migrated_policy, password_hash

ADMIN = '/api/v1/admin/discovery-policy'
DISCOVERY = '/api/v1/discovery'


def test_admin_authorizes_and_runs_one_subnet_with_manual_review(api, controlled):
    fixture = controlled
    s = fixture.s
    original = {"lab": {"networks": ["10.10.77.160/32"], "ports": [443]}}
    with s.pg.admin.begin() as connection:
        sql(connection, "UPDATE network_control.control SET policy=CAST(:policy AS jsonb)", policy=json.dumps(original))
    assert install_discovery_portal(s.pg.settings) == {'state':'CONFIRMED'}
    assert install_discovery_portal(s.pg.settings) == {'state':'CONFIRMED'}
    baseline = policy(network_namespace='lab', networks=['10.10.77.160/32'],
                      ports=[443], max_targets=1, concurrency=1, max_jobs=1)
    worker = fixture.make(baseline)
    worker.acquire()
    api.app.extensions['discovery'].update(policy=worker.policy, repository=fixture.repo,
        worker=worker, coordinator=worker.coordinator, portal_policy=True)
    editor = api.login('isolated')
    admin = api.client

    def request(client, path, body=None, method='GET', *, protect=True):
        headers = {'Origin':ORIGIN}
        if protect and method != 'GET':
            headers['X-CSRF-Token'] = csrf(client)
        return client.open(path, method=method, base_url=ORIGIN, headers=headers, json=body)

    assert request(editor, ADMIN).status_code == 403
    original_policy = request(admin, ADMIN).json['policy']
    assert original_policy['max_targets'] == 1
    inputs = dict(network_ports={'10.10.77.0/24':[443], '10.10.78.0/24':[80]},
                  max_targets=254, concurrency=3, target_timeout=0.5, job_timeout=300, max_jobs=1)
    assert request(editor, ADMIN, inputs, 'PUT').status_code == 403
    assert request(admin, ADMIN, inputs, 'PUT', protect=False).status_code == 403
    assert request(admin, ADMIN, inputs | {'concurrency':4}, 'PUT').status_code == 400
    assert request(admin, ADMIN, inputs | {'network_ports': {'8.8.8.0/24':[443]}}, 'PUT').status_code == 400
    with s.pg.admin.begin() as connection:
        for role in ('monitoring_editor', 'monitoring_operator'):
            sql(connection, """INSERT INTO security.global_role_grants VALUES
                (:id,:u,:role,'global',NULL,clock_timestamp())""", id=uuid4(), u=s.actor, role=role)
        s.identifier = uuid4()
        sql(connection, """INSERT INTO inventory.resource_identifiers
                (id,resource_id,identifier_type,identifier_value,normalized_value,namespace,source_type,
                 first_seen_at,last_seen_at,verification_status,evidence,valid_from,created_at,updated_at)
                VALUES (:id,:r,'ipv4','10.10.77.160','10.10.77.160','lab','manual',
                        now(),now(),'unverified','{}',now(),now(),now())""", id=s.identifier, r=s.rid)
    eceng = create(s, port=443)['id']
    enable(s, eceng)
    with s.pg.admin.connect() as connection:
        before_check = sql(connection, "SELECT * FROM monitoring.checks WHERE id=:id", id=eceng).one()
    saved = request(admin, ADMIN, inputs, 'PUT')
    assert saved.status_code == 200 and saved.json['policy']['network_ports'] == inputs['network_ports']
    assert request(editor, DISCOVERY+'/config').json['policy']['max_targets'] == 254
    with fixture.runtime.connect() as connection:
        restored, editable = load_discovery_policy(connection, baseline)
        assert editable and restored.snapshot() == saved.json['policy']
        assert sql(connection, """SELECT NOT has_column_privilege(current_user,
            'network_control.control','policy','UPDATE')""").scalar_one()
    with s.pg.admin.connect() as connection:
        config = sql(connection, "SELECT policy FROM network_control.control").scalar_one()
        assert {k:v for k,v in config.items() if k != '$discovery_portal'} == original
        assert sql(connection, """SELECT network_control._allowed('lab','10.10.77.160',443),
            network_control._allowed('lab','10.10.77.161',443), network_control._allowed('lab','10.10.78.1',80)""").one() == (True,False,False)

    def start(target, **extra):
        return request(editor, DISCOVERY+'/jobs', dict(network='10.10.77.0/24', target=target, **extra), 'POST')

    assert start('10.10.77.9-10.10.77.4').json['error']['code'] == 'discovery_invalid_range'
    assert start('10.10.77.250-10.10.78.2').json['error']['code'] == 'discovery_out_of_scope'
    assert start('10.10.77.0-10.10.77.255').json['error']['code'] == 'discovery_target_limit'
    assert start('10.10.77.0/24', ports=[80]).status_code == 400
    assert request(editor, DISCOVERY+'/jobs').json == {'items':[]}
    result = start('10.10.77.0/24')
    assert result.status_code == 202 and result.json['total'] == 254
    assert request(admin, ADMIN, inputs, 'PUT').status_code == 409
    assert worker.run_one()
    job = request(editor, DISCOVERY+'/jobs/'+result.json['id']).json
    assert (job['status'],job['processed'],job['total']) == ('completed',254,254)
    assert len(fixture.sockets) == 254 and all(sock.closed for sock in fixture.sockets)
    with s.pg.admin.connect() as connection:
        assert sql(connection, 'SELECT count(*) FROM inventory.resources').scalar_one() == 1
        assert sql(connection, "SELECT * FROM monitoring.checks WHERE id=:id", id=eceng).one() == before_check
        assert sql(connection, """SELECT count(*) FROM network_control.operations
            WHERE namespace='lab' AND port=443 AND closure_proof='socket_closed'""").scalar_one() == 254
    candidate = DISCOVERY+'/candidates/'+job['observations'][0]['id']
    assert request(editor, candidate).json['decision'] is None
    reviewed = request(editor, candidate+'/decision', {'mode':'associate','resource_id':str(s.rid)}, 'POST')
    assert reviewed.status_code == 200 and reviewed.json['resource']['id'] == str(s.rid)


def test_monitoring_scope_is_read_only_and_uses_the_base_controller_binding(api):
    url = '/api/v1/admin/monitoring-scope?namespace=lab'
    assert api.login('isolated').get(url,base_url=ORIGIN).status_code == 403
    response = api.client.get(url,base_url=ORIGIN)
    assert response.status_code == 200 and response.headers['Cache-Control'] == 'no-store'
    assert response.json == {'namespace':'lab','binding':{'networks':['10.42.0.0/24'],'ports':[22,443]},'paused':False}
    assert api.client.put(url,base_url=ORIGIN,headers={
        'Origin':ORIGIN,'X-CSRF-Token':csrf(api.client)},json={}).status_code == 405
