"""Portal authorization with real controller storage and simulated nftables/TCP."""

import json
from uuid import UUID, uuid4

from app.monitoring.worker import Scheduler
from installation import staging
from installation.config import Settings
from installation.discovery_portal import install_discovery_portal
from installation.monitoring_pilot import PilotStore
from installation.monitoring_portal import install_monitoring_portal
from installation.monitoring_scope import install_scope, parse_scope
from installation.staging import egress_reference
from test_discovery import policy
from test_discovery_controlled import controlled
from test_monitoring_pilot import pilot_profile
from test_monitoring_storage import WORKER, pg, sql, store
from test_monitoring_worker import Raw, due, finish
from test_security_rbac import api, migrated, migrated_policy, password_hash


def test_admin_authorizes_new_check_ports_without_changing_existing_checks(api, pilot_profile, controlled, monkeypatch):
    from installation.staging_monitoring_port import apply_port_scope
    from test_security_api import csrf
    from test_security_rbac import ORIGIN

    s = api.s
    settings = Settings(s.pg.settings.values | {"environment": "STAGING"})
    scope = parse_scope(["10.10.77.0/24=22", "10.10.77.160/32=443", "10.10.77.225/32=8503"])
    discovery = {"staging": {"network_namespace": "staging", "network_ports": {"10.10.77.0/24": [22]}}}
    legacy = {"staging": {"networks": ["10.10.77.0/24"], "ports": [22, 443, 8503]}}
    tccc, eceng, outside, tccc_id, eceng_id, outside_id = (uuid4() for _ in range(6))
    with s.pg.admin.begin() as c:
        sql(c, "UPDATE network_control.control SET policy=CAST(:policy AS jsonb)",
            policy=json.dumps(legacy | {"$discovery_portal": discovery}))
        for role in ("monitoring_editor", "monitoring_operator"):
            sql(c, "INSERT INTO security.global_role_grants VALUES(:id,:actor,:role,'global',NULL,now())",
                id=uuid4(), actor=s.actor, role=role)
        sql(c, "UPDATE inventory.resources SET display_name='CBS' WHERE id=:r", r=s.rid)
        sql(c, """UPDATE inventory.resource_identifiers SET namespace='staging',
            identifier_value='10.10.77.225', normalized_value='10.10.77.225' WHERE id=:id""", id=s.identifier)
        for rid, iid, name, address in [(tccc, tccc_id, 'TCCC', '10.10.77.225'),
                                        (eceng, eceng_id, 'ecEng', '10.10.77.160'),
                                        (outside, outside_id, 'Outside', '10.10.78.225')]:
            sql(c, """INSERT INTO inventory.resources
                (id,resource_type,display_name,attributes,administrative_state,created_at,updated_at,row_version)
                VALUES(:rid,'service',:name,'{}','active',now(),now(),1)""", rid=rid, name=name)
            sql(c, """INSERT INTO inventory.resource_identifiers
                (id,resource_id,identifier_type,identifier_value,normalized_value,namespace,source_type,
                 first_seen_at,last_seen_at,verification_status,evidence,valid_from,created_at,updated_at)
                VALUES(:id,:rid,'ipv4',:ip,:ip,'staging','manual',now(),now(),'unverified','{}',now(),now(),now())""",
                id=iid, rid=rid, ip=address)

    install_discovery_portal(settings)
    install_monitoring_portal(settings)
    install_scope(settings, 'staging', scope, {})
    database = {'host': '127.0.0.1', 'port': 5432}
    firewall = egress_reference(997, database, {}, scope)
    fail_apply = False
    requests = []

    def nft(*parts, source=None):
        nonlocal firewall
        if source is None:
            return firewall
        if parts[0] == '-f':
            if fail_apply:
                raise RuntimeError('simulated nftables error')
            firewall = source.split('\n', 1)[1].strip()
        else:
            assert parts[0] == '--check'

    def check_egress(expected, table):
        assert table == staging.EGRESS and firewall == expected

    def apply(**endpoint):
        requests.append(endpoint)
        try:
            apply_port_scope(settings, {}, 997, endpoint)
        except RuntimeError:
            return 'monitoring_scope_apply_failed'
        return None

    monkeypatch.setattr(staging, 'egress_reference',
                        lambda uid, config, targets, scope=None: egress_reference(uid, database, targets, scope))
    monkeypatch.setattr(staging, 'nft', nft)
    monkeypatch.setattr(staging, 'check_egress', check_egress)
    api.app.config['MONITORING_SCOPE_APPLY'] = apply
    client = api.login('isolated')

    def request(method, rid, iid, port, *, authorize=False):
        root = f'/api/v1/inventory/resources/{rid}/monitoring/checks'
        config = dict(identifier_id=str(iid), port=port)
        if method == 'GET':
            return client.get(root + '/target-authorization', base_url=ORIGIN, query_string=config)
        headers = {'Origin': ORIGIN, 'X-CSRF-Token': csrf(client), 'Idempotency-Key': str(uuid4())}
        return client.post(root + '/add', base_url=ORIGIN, headers=headers,
                           json=dict(config, namespace='staging', activate=True, authorize_port=authorize))

    old_checks = []
    for rid, iid, port in [(tccc, tccc_id, 8503), (eceng, eceng_id, 443)]:
        response = request('POST', rid, iid, port)
        assert response.status_code == 201 and response.json['enabled'], response.json
        old_checks.append(response.json['id'])
    assert request('POST', s.rid, s.identifier, 8501, authorize=True).status_code == 403
    assert request('GET', s.rid, s.identifier, 8501).json['state'] == 'outside_scope'
    assert requests == []

    with s.pg.admin.begin() as c:
        sql(c, """INSERT INTO security.global_role_grants VALUES
            (:id,:actor,'security_admin','global',NULL,now())""", id=uuid4(), actor=s.actor)
    assert request('GET', s.rid, s.identifier, 8501).json['state'] == 'port_authorization_required'
    assert request('POST', outside, outside_id, 8501, authorize=True).status_code == 409
    assert requests == []
    disabled = UUID(s.call('monitoring.create_check', c=uuid4(), r=s.rid, a=s.actor, k=uuid4(),
        config=json.dumps(dict(identifier_id=str(s.identifier), namespace='staging', port=8501)))['id'])
    fail_apply = True
    declined = request('POST', s.rid, s.identifier, 8501, authorize=True)
    assert declined.status_code == 503 and declined.json['error']['code'] == 'monitoring_scope_apply_failed'
    with s.pg.admin.connect() as c:
        assert sql(c, 'SELECT count(*) FROM monitoring.checks WHERE enabled').scalar_one() == 2
        assert sql(c, 'SELECT enabled FROM monitoring.checks WHERE id=:id', id=disabled).scalar_one() is False
        assert not sql(c, """SELECT network_control._monitoring_allowed('staging','10.10.77.225',8501)""").scalar_one()
    assert 'tcp dport 8501 ' not in firewall

    fail_apply = False
    new_checks = []
    for port, status in [(8501, 200), (8502, 201)]:
        response = request('POST', s.rid, s.identifier, port, authorize=True)
        assert response.status_code == status and response.json['enabled'], response.json
        new_checks.append(response.json['id'])
    expected = scope | {'10.10.77.225/32': [8501, 8502, 8503]}
    assert firewall == egress_reference(997, database, {}, expected)
    with s.pg.admin.connect() as c:
        assert sql(c, "SELECT policy->'$monitoring_scope'->'staging' FROM network_control.control").scalar_one() == expected
        assert sql(c, "SELECT policy->'$discovery_portal' FROM network_control.control").scalar_one() == discovery
        assert not sql(c, """SELECT network_control._monitoring_allowed('staging','10.10.77.226',8501)""").scalar_one()

    host = uuid4()
    discovery_worker = controlled.make(policy(network_namespace='staging'), host_id=host)
    discovery_worker.acquire()
    ids = {UUID(value) for value in old_checks + new_checks}
    for check_id in ids:
        due(s, check_id)
    storage = PilotStore(lambda: s.connect(WORKER), {}, host)
    raw = []
    def simulated_socket(*_):
        sock = Raw()
        raw.append(sock)
        return sock
    worker = Scheduler(storage, host, socket_factory=simulated_socket, prepare_leader=storage.prepare_leader)
    try:
        worker.start()
        assert worker.tick() == len(ids)
        finish(worker)
        assert len(raw) == len(ids) and all(sock.closed for sock in raw)
        with s.pg.admin.connect() as c:
            assert set(sql(c, 'SELECT check_id,technical_code FROM monitoring.results')) == {
                (check_id, 'connected') for check_id in ids
            }
    finally:
        worker.close()
