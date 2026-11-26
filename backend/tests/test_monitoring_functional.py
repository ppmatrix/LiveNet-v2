"""MON-FUNC-01: HTTP configuration through real SQL/scheduler, fake TCP only."""
from concurrent.futures import wait
import errno
from uuid import uuid4

import pytest

from test_monitoring_api import api, pg, store, create, command, config, roles, audit_count
from test_monitoring_storage import sql, leader
from test_monitoring_worker import Raw, due
from test_network_controller import storage
from test_discovery import prohibit_real_detection_sockets
from test_security_api import password_hash
from app.monitoring.worker import Scheduler


def test_http_scheduler_tcp_state_history_and_restart(api):
    a=api
    initial=a.request('GET').json
    assert initial['items']==[] and initial['service']['state']=='inactive'
    assert initial['service']['network_paused'] is False
    c=create(a)
    assert a.request('GET','/'+c['id']).json['effective_state']=='disabled'
    assert command(a,c).status_code==200
    c=a.request('GET','/'+c['id']).json
    assert c['enabled'] and c['operational_condition']=='blocked_controller'
    # Neither HTTP creation nor enable starts a worker or connects a socket.
    with a.s.pg.admin.connect() as db:
        assert sql(db,'SELECT count(*) FROM monitoring.runs').scalar_one()==0
        assert sql(db,'SELECT count(*) FROM network_control.instances').scalar_one()==0

    numbers=iter([0,0,errno.ECONNREFUSED,errno.ECONNREFUSED,errno.ECONNREFUSED,errno.EMFILE,0,0])
    raws=[]
    def fake_tcp(*args):
        raw=Raw(next(numbers));raws.append(raw);return raw
    worker=Scheduler(storage(a.s),uuid4(),socket_factory=fake_tcp)
    try:
        worker.start()
        assert a.request('GET').json['service']['state']=='leader_present'
        assert worker.tick()==0  # first occurrence remains one full interval away
        for expected in ('unknown','up','up','up','down','down','down','up'):
            due(a.s,c['id'])  # advance fixture schedule only, never sleep/probe
            assert worker.tick()==1
            done,pending=wait(tuple(worker.futures),timeout=8)
            assert not pending
            for future in done:future.result()
            assert worker.tick()==0  # no duplicate or interval catch-up
            state=a.request('GET','/'+c['id']+'/state').json
            assert state['confirmed_state']==expected
        assert len(raws)==8 and all(r.closed and r.calls==1 for r in raws)
        results=a.request('GET','/'+c['id']+'/results').json
        assert results['total']==8
        local=[r for r in results['items'] if r['technical_code']=='local_error']
        assert len(local)==1 and not local[0]['eligible']
        transitions=a.request('GET','/'+c['id']+'/transitions').json
        assert transitions['total']==3
        with a.s.pg.admin.begin() as db:
            sql(db,"UPDATE monitoring.states SET last_eligible_completed_at=clock_timestamp()-interval '181 seconds'")
        state=a.request('GET','/'+c['id']+'/state').json
        assert state['confirmed_state']=='up' and state['effective_state']=='stale'
        assert command(a,c,'disable').status_code==200
        assert worker.tick()==0
        assert worker.close()
    finally:
        worker.close(timeout=5)
    assert a.request('GET').json['service']['state']=='inactive'
    assert a.request('GET','/'+c['id']).json['effective_state']=='disabled'
    restarted=Scheduler(storage(a.s),uuid4(),socket_factory=lambda *a:pytest.fail('No replay'))
    try:
        restarted.start();assert restarted.tick()==0
    finally:assert restarted.close()
    with a.s.pg.admin.connect() as db:
        assert sql(db,'SELECT count(*) FROM monitoring.results').scalar_one()==8
        assert sql(db,"SELECT count(*) FROM network_control.operations WHERE status='closed' AND closure_proof='socket_closed'").scalar_one()==8
        assert sql(db,"SELECT count(*) FROM network_control.operations WHERE status IN ('reserved','in_flight','uncertain')").scalar_one()==0
        assert sql(db,'SELECT row_version FROM inventory.resources').scalar_one()==1


def test_discovery_leadership_does_not_report_monitoring_active(api):
    owner=leader(api.s,'discovery')
    try:
        response=api.request('GET')
        assert response.status_code==200 and response.json['service']['state']=='inactive'
        with api.s.pg.admin.begin() as db:sql(db,'UPDATE network_control.control SET paused=true')
        assert api.request('GET').json['service']['network_paused'] is True
    finally:owner.connection.close()


@pytest.mark.parametrize('port',[80,3389])
def test_policy_rejects_creation_and_edit_transactionally(api,port):
    a=api
    r=a.request('POST',body=config(a)|dict(port=port),**{'Idempotency-Key':str(uuid4())})
    assert r.status_code==409 and r.json['error']['code']=='target_not_allowed'
    assert audit_count(a)==0
    with a.s.pg.admin.connect() as db:
        assert sql(db,'SELECT count(*) FROM monitoring.checks').scalar_one()==0
        assert sql(db,'SELECT count(*) FROM monitoring.command_receipts').scalar_one()==0
    c=create(a)
    r=command(a,c,'patch',body=dict(port=port))
    assert r.status_code==409 and audit_count(a)==1
    detail=a.request('GET','/'+c['id']).json
    assert detail['port']==22 and detail['revision']==detail['row_version']==1


def test_missing_namespace_binding_or_changed_network_blocks_configuration(api):
    a=api
    with a.s.pg.admin.begin() as db:
        sql(db,"UPDATE network_control.control SET policy='{}'")
    r=a.request('POST',body=config(a),**{'Idempotency-Key':str(uuid4())})
    assert r.status_code==409 and audit_count(a)==0
    with a.s.pg.admin.begin() as db:
        sql(db,'''UPDATE network_control.control SET policy='{"lab":{"networks":["10.43.0.0/24"],"ports":[22]}}' ''')
    r=a.request('POST',body=config(a),**{'Idempotency-Key':str(uuid4())})
    assert r.status_code==409 and audit_count(a)==0


def test_service_status_is_scoped_and_has_no_domain_writes(api,monkeypatch):
    from sqlalchemy import false
    a=api
    before=audit_count(a)
    for _ in range(2):
        response=a.request('GET');assert response.status_code==200
        assert set(response.json['service'])=={'state','network_paused','observed_at'}
    assert audit_count(a)==before
    with a.s.pg.admin.connect() as db:
        assert sql(db,'SELECT count(*) FROM network_control.instances').scalar_one()==0
    monkeypatch.setattr(a.app.extensions['inventory'].access,'read_scope',lambda _:false())
    assert a.request('GET').status_code==404
    roles(a,'inventory_reader')
    assert a.request('GET').status_code==403
