"""Standard factory, INV-ID barriers and rollback against disposable PG only."""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
from threading import Event
from uuid import UUID,uuid4
import json
import time

import pytest
from sqlalchemy import create_engine,text,true
from sqlalchemy.engine import URL,RootTransaction
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import NullPool

from test_monitoring_storage import pg,store,sql,create,enable,leader,claim,WORKER
from test_discovery import prohibit_real_detection_sockets,policy
from test_monitoring_api import api,password_hash,csrf,ORIGIN
from test_network_controller import storage,FakeSocket
from app import create_app
from app.inventory.closing import IdentifierCloser
from app.inventory.access import InventoryIdentity
from app.inventory.routes import InventoryDependencies
from app.inventory import identifiers
from app.network_control.controller import Controller,Blocked
from installation.network_runtime import NetworkSettings,select_mode
from installation import Refused


@pytest.fixture
def close_api(api):
    api.app.extensions['inventory'].identifier_closer=IdentifierCloser(timeout=.2)
    path='/api/v1/inventory/resources/'+str(api.s.rid)+'/identifiers/'+str(api.s.identifier)+'/close'
    def post(version=1):return api.client.post(path,base_url=ORIGIN,json=dict(row_version=version),headers={'Origin':ORIGIN,'X-CSRF-Token':csrf(api.client)})
    return api,post


def runtime_engine(s):return create_engine(URL.create('postgresql+psycopg',username='mon_test_runtime',host=str(s.pg.sock),database='mon_disp_storage_test'),poolclass=NullPool,hide_parameters=True)


def test_post_schema_without_config_never_selects_legacy(store):
    s=store;e=runtime_engine(s)
    try:
        mode,required=select_mode(s.pg.settings,e.connect,policy())
        assert mode=='blocked' and required
        wrong=SimpleNamespace(values=dict(database=dict(s.pg.settings.values['database'],system_identifier='1'),roles=s.pg.settings.values['roles']))
        with pytest.raises(Refused):select_mode(wrong,e.connect,policy())
    finally:e.dispose()


def test_explicit_controlled_requires_namespace_and_matching_policy(store):
    s=store;e=runtime_engine(s);settings=NetworkSettings('controlled',uuid4(),'lab')
    try:
        assert select_mode(s.pg.settings,e.connect,policy(network_namespace='lab'),settings)==('controlled',True)
        with pytest.raises(Refused):select_mode(s.pg.settings,e.connect,policy(),settings)
        with pytest.raises(Refused):select_mode(s.pg.settings,e.connect,policy(network_namespace='other'),settings)
        with pytest.raises(Refused):select_mode(s.pg.settings,e.connect,policy(network_namespace='lab',ports=[80]),settings)
    finally:e.dispose()


@pytest.mark.parametrize('mode',['legacy','typo',True])
def test_private_config_cannot_request_legacy(tmp_path,mode):
    p=tmp_path/'network.json';p.write_text(json.dumps(dict(version=1,mode=mode,host_id=str(uuid4()),discovery_namespace='lab')));p.chmod(0o600)
    with pytest.raises(Refused):NetworkSettings.load(p)


def test_standard_factory_selects_only_controlled_when_explicit(store,tmp_path,monkeypatch):
    from installation.runtime import create_standard_app
    from app.discovery.controlled import ControlledWorker
    s=store;e=runtime_engine(s)
    value=dict(s.pg.settings.values);value.update(environment='DEV',https=dict(origin=ORIGIN),csrf_key_file='synthetic',frontend_dist=str(tmp_path))
    settings=SimpleNamespace(values=value)
    monkeypatch.setattr('installation.runtime.Settings.load',lambda _:settings)
    monkeypatch.setattr('installation.runtime.runtime_connection',lambda _:e.connect())
    monkeypatch.setattr('installation.runtime._secret',lambda _:'synthetic-key-at-least-thirty-two-characters')
    network=tmp_path/'network.json';network.write_text(json.dumps(dict(version=1,mode='controlled',host_id=str(uuid4()),discovery_namespace='lab')));network.chmod(0o600)
    discovery=tmp_path/'discovery.json';discovery.write_text(json.dumps(policy(network_namespace='lab').snapshot()));discovery.chmod(0o600)
    monkeypatch.setenv('LIVENET_NETWORK_CONFIG',str(network));monkeypatch.setenv('LIVENET_DISCOVERY_CONFIG',str(discovery))
    # Actual election/common registration, no thread and no queued jobs/probes.
    monkeypatch.setattr(ControlledWorker,'start',lambda self:self.acquire())
    app=create_standard_app('synthetic');worker=app.extensions['discovery']['worker']
    try:
        assert isinstance(worker,ControlledWorker) and worker.coordinator.state=='READY'
        assert app.extensions['network_mode']=='controlled' and app.extensions['inventory'].identifier_closer is not None
        assert worker.network_controller is not None
    finally:worker.close();e.dispose()


def test_required_mode_missing_dependencies_does_not_create_worker(monkeypatch):
    from app.discovery.worker import Worker
    from app.discovery.controlled import ControlledWorker
    monkeypatch.setattr(Worker,'start',lambda _:pytest.fail('legacy startup forbidden'))
    monkeypatch.setattr(ControlledWorker,'start',lambda _:pytest.fail('missing dependencies forbidden'))
    app=create_app('testing',discovery_mode='controlled',discovery_policy=policy())
    assert app.extensions['discovery']['worker'] is None
    assert app.extensions['discovery']['coordinator'].state=='BLOCKED'


def test_close_preserves_dto_history_and_single_version_audit(close_api):
    a,post=close_api;r=post();assert r.status_code==200,r.json
    assert r.json['changed'] and r.json['resource_row_version']==2 and r.json['identifier']['state']=='closed'
    again=post();assert again.status_code==200 and not again.json['changed'] and again.json['resource_row_version']==2
    with a.s.pg.admin.connect() as c:
        assert sql(c,"SELECT count(*) FROM audit.events WHERE action='inventory.identifier.closed'").scalar_one()==1
        assert sql(c,'SELECT count(*) FROM discovery.decisions').scalar_one()==0
        assert sql(c,'SELECT count(*) FROM inventory.resource_identifiers').scalar_one()==1


def test_remote_unknown_owner_timeout_keeps_open_and_blocks_t2(close_api):
    a,post=close_api;r=create(a.s);enable(a.s,r['id']);owner=leader(a.s);_,run,op=claim(a.s,owner,r['id'])
    response=post();assert response.status_code==503 and response.json['error']['code']=='operation_busy'
    with a.s.pg.admin.connect() as c:
        assert sql(c,'SELECT valid_until FROM inventory.resource_identifiers').scalar_one() is None
        assert sql(c,'SELECT row_version FROM inventory.resources').scalar_one()==1
        assert sql(c,'SELECT status FROM network_control.identifier_barriers').scalar_one()=='closing'
    with pytest.raises(Exception,match='CLOSING'):a.s.call('network_control.start_operation',o=op,i=owner.id,_role=WORKER)
    listing=a.client.get('/api/v1/inventory/resources/'+str(a.s.rid)+'/identifiers',base_url=ORIGIN)
    assert listing.json['items'][0]['network_admission']=='closing' and listing.json['items'][0]['state']=='active'
    # The original owner explicitly invalidates the right before acknowledging.
    a.s.call('network_control.close_operation',o=op,i=owner.id,proof='no_socket_created',_role=WORKER)
    assert post().status_code==200


def test_c1_concurrent_with_active_local_socket_waits_for_physical_close(close_api):
    a,post=close_api;r=create(a.s);enable(a.s,r['id']);owner=leader(a.s)
    ctl=Controller(storage(a.s),owner.id,owner.epoch)
    with a.s.pg.admin.begin() as c:sql(c,"UPDATE monitoring.schedule SET anchor_at=clock_timestamp()-interval '60 seconds',next_due_at=clock_timestamp()-interval '1 second'")
    permit=ctl.claim_monitoring(UUID(r['id']));entered=Event();release=Event()
    def action(ctx):entered.set();assert release.wait(4);return None
    sock=FakeSocket(action=action)
    a.app.extensions['inventory'].identifier_closer=IdentifierCloser(lambda:(ctl,),timeout=.2)
    with ThreadPoolExecutor(max_workers=1) as pool:
        future=pool.submit(ctl.execute,permit,lambda:sock)
        try:
            assert entered.wait(4);response=post();assert response.status_code==503 and not sock.closed
        finally:release.set()
        future.result(timeout=5)
    assert sock.closed and sock.calls==1
    assert post().status_code==200
    with a.s.pg.admin.connect() as c:assert sql(c,"SELECT count(*) FROM audit.events WHERE action='inventory.identifier.closed'").scalar_one()==1


def test_close_version_and_scope_are_preserved(close_api,monkeypatch):
    a,post=close_api;assert post(2).status_code==409
    from sqlalchemy import false
    monkeypatch.setattr(a.app.extensions['inventory'].access,'update_scope',lambda _:false())
    assert post().status_code==404
    with a.s.pg.admin.connect() as c:assert sql(c,'SELECT count(*) FROM network_control.identifier_barriers').scalar_one()==0


def test_two_concurrent_close_requests_have_one_final_effect(close_api):
    a,_=close_api;path='/api/v1/inventory/resources/'+str(a.s.rid)+'/identifiers/'+str(a.s.identifier)+'/close'
    token=csrf(a.client);cookies=list(a.client._cookies.values())
    def close(_):
        client=a.app.test_client()
        for cookie in cookies:client.set_cookie(cookie.key,cookie.value,domain=cookie.domain,secure=cookie.secure)
        return client.post(path,base_url=ORIGIN,json={'row_version':1},headers={'Origin':ORIGIN,'X-CSRF-Token':token})
    with ThreadPoolExecutor(max_workers=2) as pool:results=list(pool.map(close,range(2)))
    assert [r.status_code for r in results]==[200,200]
    assert sum(r.json['changed'] for r in results)==1
    with a.s.pg.admin.connect() as db:
        assert sql(db,'SELECT row_version FROM inventory.resources').scalar_one()==2
        assert sql(db,"SELECT count(*) FROM audit.events WHERE action='inventory.identifier.closed'").scalar_one()==1


@pytest.mark.parametrize('boundary',['C1','C2'])
def test_close_commit_uncertainty_does_not_reapply_or_unblock(close_api,monkeypatch,boundary):
    from sqlalchemy import event
    from sqlalchemy.exc import SAWarning
    a,post=close_api;engine=a.app.extensions['inventory']._session_factory.kw['bind'];target=[None];fired=[];commit=RootTransaction.commit
    def mark(conn,cursor,statement,params,context,many):
        name='begin_identifier_close' if boundary=='C1' else 'finish_identifier_close'
        if name in statement and not fired:target[0]=conn._transaction
    def lost(tx):
        if tx is target[0] and not fired:
            commit(tx);fired.append(True);raise OSError('lost COMMIT response')
        return commit(tx)
    event.listen(engine,'before_cursor_execute',mark);monkeypatch.setattr(RootTransaction,'commit',lost)
    try:
        with pytest.warns(SAWarning,match='transaction already deassociated'):response=post()
    finally:event.remove(engine,'before_cursor_execute',mark)
    assert response.status_code==503 and fired
    with a.s.pg.admin.connect() as db:
        status=sql(db,'SELECT status FROM network_control.identifier_barriers').scalar_one()
        assert status==('closing' if boundary=='C1' else 'closed')
    assert post().status_code==200
    with a.s.pg.admin.connect() as db:assert sql(db,"SELECT count(*) FROM audit.events WHERE action='inventory.identifier.closed'").scalar_one()==1


def test_paused_binding_requires_explicit_restart_after_authorized_unpause(store):
    s=store;e=runtime_engine(s);config=NetworkSettings('controlled',uuid4(),'lab')
    try:
        with s.pg.admin.begin() as db:sql(db,'UPDATE network_control.control SET paused=true')
        assert select_mode(s.pg.settings,e.connect,policy(network_namespace='lab'),config)==('blocked',True)
        with s.pg.admin.begin() as db:sql(db,'UPDATE network_control.control SET paused=false')
        assert select_mode(s.pg.settings,e.connect,policy(network_namespace='lab'),config)==('controlled',True)
    finally:e.dispose()
