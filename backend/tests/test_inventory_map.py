"""Map reads through the normal API and runtime role on disposable PostgreSQL."""
import json
from datetime import datetime, timezone
from uuid import uuid4

import pytest

from app.inventory.models import Resource
from installation.admin import grant_inventory_details, grant_inventory_map
from test_monitoring_storage import WORKER, claim, create, enable, leader, pg, sql, store
from test_security_api import csrf
from test_security_rbac import ORIGIN, api, migrated, migrated_policy, password_hash


def test_map_reads_only_current_hosts_visible_on_both_ends(api, monkeypatch):
    s = api.s
    client = api.login('isolated')
    hidden = uuid4()
    host = uuid4()
    other = uuid4()
    base = f'/api/v1/inventory/resources/{s.rid}'
    with s.pg.admin.begin() as connection:
        sql(connection, "UPDATE inventory.resources SET display_name='ecEng' WHERE id=:id", id=s.rid)
        for rid, name in [(host, 'Alojador de teste'), (hidden, 'Alojador reservado'), (other, 'ecEng cópia')]:
            sql(connection, """INSERT INTO inventory.resources
                (id, resource_type, display_name, attributes, administrative_state, created_at, updated_at, row_version)
                VALUES (:id, 'service', :name, '{}', 'active', now(), now(), 1)""", id=rid, name=name)

    def get(path=base + '/hosts', as_client=client):
        return as_client.get(path, base_url=ORIGIN)

    assert get('/api/v1/inventory/resources?name=ECENG').json['total'] == 1
    assert get('/api/v1/inventory/resources?name=%25').json['total'] == 0
    assert get('/api/v1/inventory/resources?name=%00').status_code == 400
    assert get().json == {'items': []}
    assert get(as_client=api.client).status_code == 403
    assert get(as_client=api.app.test_client()).status_code == 401

    with s.pg.admin.begin() as connection:
        for source, target, kind, start, end in [
            (host, s.rid, 'hosts', -2, None),
            (host, s.rid, 'hosts', -1, None),
            (hidden, s.rid, 'hosts', -1, None),
            (other, s.rid, 'hosts', -2, -1),
            (other, s.rid, 'hosts', 1, None),
            (other, s.rid, 'depends_on', -1, None),
            (s.rid, other, 'hosts', -1, None),
        ]:
            sql(connection, """INSERT INTO inventory.resource_relations
                (id, source_resource_id, target_resource_id, relation_type, source_type,
                 source_instance, evidence, valid_from, valid_until)
                VALUES (:id,:source,:target,:kind,'manual','test','{"private_reference":"test"}',
                    now() + :start * interval '1 day', now() + :end * interval '1 day')""",
                id=uuid4(), source=source, target=target, kind=kind, start=start, end=end)

    response = get()
    assert response.status_code == 200
    assert {item['id'] for item in response.json['items']} == {str(host), str(hidden)}
    assert len(response.json['items']) == 2
    assert 'private_reference' not in response.get_data(as_text=True)
    assert get(f'/api/v1/inventory/resources/{host}/hosts').json == {'items': []}

    access = api.app.extensions['inventory'].access
    monkeypatch.setattr(access, 'read_scope', lambda _: Resource.id != hidden)
    assert [item['id'] for item in get().json['items']] == [str(host)]
    monkeypatch.setattr(access, 'read_scope', lambda _: Resource.id != s.rid)
    assert get().status_code == get(f'/api/v1/inventory/resources/{uuid4()}/hosts').status_code == 404



def test_overview_returns_only_visible_active_hosting_branches(api, monkeypatch):
    s = api.s
    client = api.login('isolated')
    path = '/api/v1/inventory/map'
    def read(using=client):
        return using.get(path, base_url=ORIGIN)

    assert read(api.app.test_client()).status_code == 401
    assert read(api.client).status_code == 403
    assert read().json == {'resources': [
        {'id': str(s.rid), 'display_name': 'isolated fixture', 'resource_type': 'service', 'manual_power': None},
    ], 'edges': []}
    network, cluster, pve01, cloudflare, pve02, vm, tensor, windows, nas, hidden = (uuid4() for _ in range(10))
    guest = s.rid
    with s.pg.admin.begin() as connection:
        sql(connection, """UPDATE inventory.resources SET display_name='ecEng', resource_type='container'
            WHERE id=:id""", id=guest)
        for rid, name, resource_type in [
            (network, 'ppmatrix', 'network'), (cluster, 'Proxmox', 'cluster'),
            (pve01, 'pve01', 'physical_host'), (cloudflare, 'cloudflare', 'virtual_machine'),
            (pve02, 'pve02', 'physical_host'), (vm, 'eceng-final', 'virtual_machine'),
            (tensor, 'TensorCore', 'physical_host'), (windows, 'PC Windows', 'physical_host'),
            (nas, 'NAS Synology', 'storage_device'), (hidden, 'Reservado', 'network'),
        ]:
            sql(connection, """INSERT INTO inventory.resources
                (id, resource_type, display_name, attributes, administrative_state, created_at, updated_at, row_version)
                VALUES (:id, :resource_type, :name, '{}', 'active', now(), now(), 1)""",
                id=rid, name=name, resource_type=resource_type)
        for source,target,kind,valid_from,valid_until in [
            (pve01,cloudflare,'hosts',-2,None), (pve01,cloudflare,'hosts',-1,None),
            (pve02,vm,'hosts',-1,None), (vm,guest,'hosts',-1,None),
            (cluster,network,'connected_to',-1,None), (network,cluster,'connected_to',-1,None),
            (tensor,network,'connected_to',-1,None), (windows,network,'connected_to',-1,None),
            (nas,network,'connected_to',-1,None), (pve01,cluster,'member_of',-1,None),
            (pve02,cluster,'member_of',-1,None), (hidden,cloudflare,'connected_to',-1,None),
            (vm,hidden,'connected_to',-1,None), (pve01,guest,'hosts',-2,-1),
            (cloudflare,vm,'hosts',1,None), (vm,pve01,'depends_on',-1,None),
            (windows,nas,'connected_to',-1,None), (nas,windows,'member_of',-1,None),
        ]:
            sql(connection, """INSERT INTO inventory.resource_relations
                (id,source_resource_id,target_resource_id,relation_type,source_type,evidence,valid_from,valid_until)
                VALUES(gen_random_uuid(),:source,:target,:kind,'manual','{"reference":"private fixture"}',
                    now() + :start * interval '1 day', now() + :end * interval '1 day')""",
                source=source,target=target,kind=kind,start=valid_from,end=valid_until)
    access = api.app.extensions['inventory'].access
    monkeypatch.setattr(access, 'read_scope', lambda _: Resource.id != hidden)

    response = read()
    assert response.status_code == 200
    assert {row['id'] for row in response.json['resources']} == set(map(
        str, (network, cluster, pve01, cloudflare, pve02, vm, guest, tensor, windows, nas)))
    assert {(edge['parent_id'], edge['child_id'], edge['relation_type']) for edge in response.json['edges']} == {
        (str(pve01), str(cloudflare), 'hosts'), (str(pve02), str(vm), 'hosts'), (str(vm), str(guest), 'hosts'),
        (str(network), str(cluster), 'connected_to'), (str(network), str(tensor), 'connected_to'),
        (str(network), str(windows), 'connected_to'), (str(network), str(nas), 'connected_to'),
        (str(cluster), str(pve01), 'member_of'), (str(cluster), str(pve02), 'member_of'),
    }
    assert 'private fixture' not in response.get_data(as_text=True)


def test_existing_installation_can_add_just_map_select(api):
    s = api.s
    role = s.pg.settings.values['roles']['runtime']

    def privileges():
        with s.pg.admin.connect() as connection:
            return tuple(sql(connection, """SELECT has_table_privilege(:role, 'inventory.resource_relations', 'SELECT'),
                has_table_privilege(:role, 'inventory.resource_relations', 'INSERT,UPDATE,DELETE,TRUNCATE')""",
                role=role).one())

    assert privileges() == (True, False)  # Clean install.
    with s.pg.admin.begin() as connection:
        connection.exec_driver_sql('REVOKE SELECT ON inventory.resource_relations FROM ' +
                                   connection.dialect.identifier_preparer.quote(role))
    try:
        assert privileges() == (False, False)
        assert grant_inventory_map(s.pg.settings) == {'state': 'CONFIRMED'}
        assert grant_inventory_map(s.pg.settings) == {'state': 'CONFIRMED'}
        assert privileges() == (True, False)
    finally:
        if not privileges()[0]:
            grant_inventory_map(s.pg.settings)


def test_operator_details_survive_reads_and_do_not_change_eceng_check(api):
    s = api.s
    runtime = s.pg.settings.values["roles"]["runtime"]
    with s.pg.admin.begin() as connection:
        connection.exec_driver_sql(
            f'REVOKE UPDATE(attributes) ON inventory.resources FROM {runtime}'
        )
        sql(connection, """UPDATE inventory.resources SET display_name='ecEng', resource_type='container',
            attributes=jsonb_build_object('legacy',true) WHERE id=:r""", r=s.rid)
        s.identifier = uuid4()
        sql(connection, """INSERT INTO inventory.resource_identifiers
                (id,resource_id,identifier_type,identifier_value,normalized_value,namespace,source_type,
                 first_seen_at,last_seen_at,verification_status,evidence,valid_from,created_at,updated_at)
                VALUES (:id,:r,'ipv4','10.10.77.160','10.10.77.160','lab','manual',
                        now(),now(),'unverified','{}',now(),now(),now())""", id=s.identifier, r=s.rid)
        sql(connection, "UPDATE network_control.control SET policy=CAST(:policy AS jsonb)",
            policy=json.dumps({"lab": {"networks": ["10.10.77.160/32"], "ports": [443]}}))
        sql(connection, """INSERT INTO security.global_role_grants VALUES(:id,:u,'monitoring_operator',
            'global',NULL,clock_timestamp()),(:editor,:u,'monitoring_editor','global',NULL,clock_timestamp())""",
            id=uuid4(), editor=uuid4(), u=s.actor)

    assert grant_inventory_details(s.pg.settings) == {"state": "CONFIRMED"}
    check = create(s, port=443)["id"]
    enable(s, check)
    worker = leader(s)
    for _ in range(2):
        admitted, run, operation = claim(s, worker, check)
        assert admitted["status"] == "admitted"
        s.call('network_control.start_operation', o=operation, i=worker.id, _role=WORKER)
        assert s.call('monitoring.complete_run', r=run, o=operation, i=worker.id,
                      result=uuid4(), code='connected', t=datetime.now(timezone.utc),
                      duration=1, _role=WORKER) == 'applied'

    client = api.login('isolated')
    path = f'/api/v1/inventory/resources/{s.rid}'
    headers = {'Origin': ORIGIN, 'X-CSRF-Token': csrf(client)}

    def get():
        return client.get(path, base_url=ORIGIN).json

    def patch(version, **details):
        return client.patch(path, base_url=ORIGIN, headers=headers,
                            json=dict(resource_type='container', display_name='ecEng', description=None,
                                      administrative_state='active', row_version=version, **details))

    def monitor_snapshot():
        with s.pg.admin.connect() as c:
            return tuple(sql(c, query).all() for query in (
                "SELECT * FROM monitoring.checks",
                "SELECT * FROM monitoring.states",
                "SELECT * FROM monitoring.results ORDER BY id",
            ))

    before = monitor_snapshot()
    assert get()['notes'] is get()['manual_power'] is get()['ssh_alias'] is None
    assert patch(1, notes='Linha 1\nLinha 2', manual_power='off', ssh_alias='eceng-final').status_code == 200
    assert get()['notes'] == 'Linha 1\nLinha 2' and get()['ssh_alias'] == 'eceng-final'
    entry = client.get('/api/v1/inventory/map', base_url=ORIGIN).json['resources'][0]
    assert entry == dict(id=str(s.rid), display_name='ecEng', resource_type='container', manual_power='off')
    assert patch(1, notes='rascunho antigo').status_code == 409
    assert patch(2, notes='Notas revistas', manual_power='on').status_code == 200
    assert get()['notes'] == 'Notas revistas' and get()['manual_power'] == 'on'
    assert patch(3, notes=None, manual_power=None, ssh_alias=None).status_code == 200
    current = get()
    assert current['notes'] is current['manual_power'] is current['ssh_alias'] is None
    assert current['attributes'] == {'legacy': True} and current['administrative_state'] == 'active'
    assert monitor_snapshot() == before
    assert client.patch(path, base_url=ORIGIN, headers=headers,
                        json=dict(resource_type='container', display_name='ecEng', description=None,
                                  administrative_state='active', row_version=4, ssh_alias='--invalid')).status_code == 400
    with s.pg.admin.begin() as connection:
        sql(connection, "DELETE FROM security.global_role_grants WHERE user_id=:id AND role='inventory_editor'",
            id=s.actor)
    assert get()['id'] == str(s.rid)
    assert patch(4, notes='Sem permissão').status_code == 403


def test_resource_availability_aggregates_current_checks_and_respects_scope(api, monkeypatch):
    s = api.s
    client = api.login('isolated')
    path = '/api/v1/monitoring/resource-availability'

    def read(using=client):
        return using.get(path, base_url=ORIGIN)

    def state(expected):
        response = read()
        assert response.status_code == 200 and response.headers['Cache-Control'] == 'no-store'
        assert response.json == {'items': [{'resource_id': str(s.rid), 'state': expected}]}

    def observe(check, code, count):
        for _ in range(count):
            admitted, run, operation = claim(s, worker, check)
            assert admitted['status'] == 'admitted'
            s.call('network_control.start_operation', o=operation, i=worker.id, _role=WORKER)
            assert s.call('monitoring.complete_run', r=run, o=operation, i=worker.id,
                          result=uuid4(), code=code, t=datetime.now(timezone.utc),
                          duration=1, _role=WORKER) == 'applied'

    assert read(api.app.test_client()).status_code == 401
    assert read(api.client).status_code == 403
    assert read().json == {'items': []}
    with s.pg.admin.begin() as connection:
        for role in ('monitoring_editor', 'monitoring_operator'):
            sql(connection, """INSERT INTO security.global_role_grants VALUES
                (:id,:u,:role,'global',NULL,clock_timestamp())""", id=uuid4(), u=s.actor, role=role)
        sql(connection, """UPDATE inventory.resources SET attributes=jsonb_build_object('manual_power','off')
            WHERE id=:r""", r=s.rid)
    primary = create(s, port=443)['id']
    secondary = create(s, port=22)['id']
    enable(s, primary)
    enable(s, secondary)
    worker = leader(s)
    state('unknown')
    observe(primary, 'connected', 2)
    state('up')
    assert client.get(path+'?resource_id='+str(s.rid),base_url=ORIGIN).json == read().json
    assert client.get(path+'?resource_id='+str(uuid4()),base_url=ORIGIN).json == {'items': []}

    observe(secondary, 'refused', 3)
    state('down')
    with s.pg.admin.begin() as connection:
        sql(connection, """UPDATE monitoring.states
            SET last_eligible_completed_at=statement_timestamp()-interval '1 hour' WHERE check_id=:id""",
            id=secondary)
    state('up')
    with s.pg.admin.begin() as connection:
        sql(connection, """UPDATE monitoring.states
            SET last_eligible_completed_at=statement_timestamp()-interval '1 hour' WHERE check_id=:id""",
            id=primary)
        sql(connection, """UPDATE inventory.resources SET attributes=jsonb_build_object('manual_power','on')
            WHERE id=:r""", r=s.rid)
    state('unknown')
    access = api.app.extensions['inventory'].access
    monkeypatch.setattr(access, 'read_scope', lambda _: Resource.id != s.rid)
    assert read().json == {'items': []}


def test_tensorcore_network_write_reuses_and_replaces_manual_links(api, monkeypatch):
    s = api.s
    client = api.login('isolated')
    tensor = s.rid
    lan, new_lan, other_lan, cluster, hidden = (uuid4() for _ in range(5))
    path = f'/api/v1/inventory/resources/{tensor}/networks'
    map_path = '/api/v1/inventory/map'
    headers = {'Origin':ORIGIN,'X-CSRF-Token':csrf(client)}

    with s.pg.admin.begin() as c:
        sql(c,"UPDATE inventory.resources SET display_name='TensorCore',resource_type='physical_host' WHERE id=:id",
            id=tensor)
        for rid,name,kind in [(lan,'ppmatrix','network'),(new_lan,'Outra rede','network'),
                              (other_lan,'Rede de gestão','network'),(cluster,'Proxmox','cluster'),
                              (hidden,'Reservada','network')]:
            sql(c,"""INSERT INTO inventory.resources
                (id,resource_type,display_name,attributes,administrative_state,created_at,updated_at,row_version)
                VALUES(:id,:kind,:name,'{}','active',now(),now(),1)""",id=rid,kind=kind,name=name)
        for source,target in ((cluster,lan),(other_lan,tensor)):
            sql(c,"""INSERT INTO inventory.resource_relations
                (id,source_resource_id,target_resource_id,relation_type,source_type,valid_from)
                VALUES(gen_random_uuid(),:source,:target,'connected_to','manual',now())""",
                source=source,target=target)
    grant_inventory_map(s.pg.settings,proxmox_import=True)

    def put(network,previous=None):
        data={'network_id':str(network)}
        if previous is not None:
            data['replace_network_id']=str(previous)
        return client.put(path,base_url=ORIGIN,headers=headers,json=data)

    def edges():
        return {(row['parent_id'],row['child_id'],row['relation_type'])
                for row in client.get(map_path,base_url=ORIGIN).json['edges']}

    assert put(cluster).status_code==400
    assert client.put(path,base_url=ORIGIN,json={'network_id':str(lan)}).status_code==403
    access=api.app.extensions['inventory'].access
    with monkeypatch.context() as patch:
        patch.setattr(access,'read_scope',lambda _: Resource.id!=hidden)
        assert put(hidden).status_code==404
        patch.setattr(access,'update_scope',lambda _: None)
        assert put(lan).status_code==403

    assert put(other_lan).status_code==200  # The reciprocal row is equivalent.
    first=put(lan)
    assert first.status_code==200, first.json
    assert {item['id'] for item in first.json['items']}=={str(lan),str(other_lan)}
    assert put(lan).json==first.json
    assert {(str(lan),str(cluster),'connected_to'),(str(lan),str(tensor),'connected_to')}<=edges()

    moved=put(new_lan,lan)
    assert moved.status_code==200, moved.json
    assert put(new_lan,lan).json==moved.json
    assert {item['id'] for item in moved.json['items']}=={str(new_lan),str(other_lan)}
    assert edges()=={(str(lan),str(cluster),'connected_to'),(str(other_lan),str(tensor),'connected_to'),
                     (str(new_lan),str(tensor),'connected_to')}
    with s.pg.admin.connect() as c:
        assert sql(c,"""SELECT count(*), count(valid_until) FROM inventory.resource_relations
            WHERE source_resource_id=:r AND target_resource_id=:n""",r=tensor,n=lan).one()==(1,1)
        assert sql(c,"SELECT count(*) FROM audit.events WHERE action='inventory.network_link.updated'").scalar_one()==2


def test_resource_media_is_versioned_scoped_and_omitted_from_json(api, monkeypatch):
    from io import BytesIO

    from PIL import Image

    client = api.login('isolated')
    path = f'/api/v1/inventory/resources/{api.s.rid}'
    image_path = path + '/image'
    before = client.get(path, base_url=ORIGIN).json
    assert before['link'] is None and not before['has_image']
    assert client.get(image_path, base_url=ORIGIN).status_code == 404

    def patch(version, link, **parts):
        data = {field: before[field] for field in
                ('resource_type', 'display_name', 'description', 'administrative_state')}
        data.update(row_version=version, link=link)
        headers = {'Origin': ORIGIN, 'X-CSRF-Token': csrf(client)}
        if parts:
            return client.patch(path, base_url=ORIGIN, headers=headers, content_type='multipart/form-data',
                                data=dict(resource=json.dumps(data), **parts))
        return client.patch(path, base_url=ORIGIN, headers=headers, json=data)

    def upload(size, color):
        stream = BytesIO()
        Image.new('RGB', size, color).save(stream, format='PNG')
        stream.seek(0)
        return stream, 'photo.png'

    link = 'http://nas.lab:8080/#status'
    saved = patch(before['row_version'], link, image=upload((20, 40), 'red'))
    assert saved.status_code == 200
    assert saved.json['link'] == link and saved.json['has_image']
    assert saved.json['attributes'] == before['attributes']
    map_item, = client.get('/api/v1/inventory/map', base_url=ORIGIN).json['resources']
    assert map_item['has_image'] is True
    assert map_item['link'] == link

    original = client.get(image_path, base_url=ORIGIN)
    assert original.mimetype == 'image/webp'
    assert 'no-store' in original.headers['Cache-Control']
    assert original.headers['X-Content-Type-Options'] == 'nosniff'
    assert api.app.test_client().get(image_path, base_url=ORIGIN).status_code == 401
    assert api.client.get(image_path, base_url=ORIGIN).status_code == 403
    with monkeypatch.context() as denied:
        denied.setattr(api.app.extensions['inventory'].access, 'read_scope',
                       lambda _: Resource.id != api.s.rid)
        assert client.get(image_path, base_url=ORIGIN).status_code == 404

    version = saved.json['row_version']
    assert patch(version, 'javascript:alert(1)').status_code == 400
    assert patch(version, link, image=(BytesIO(b'invalid'), 'fake.png')).json['error']['code'] == 'invalid_image'
    assert patch(version, link, image=upload((4097, 1), 'red')).status_code == 400
    assert patch(version, link, image=(BytesIO(bytes(769 * 1024)), 'large.png')).status_code == 400
    assert patch(before['row_version'], link, image=upload((30, 60), 'blue')).status_code == 409
    assert client.get(image_path, base_url=ORIGIN).data == original.data

    replaced = patch(version, link, image=upload((30, 60), 'blue'))
    assert replaced.status_code == 200
    with Image.open(BytesIO(client.get(image_path, base_url=ORIGIN).data)) as image:
        assert image.size == (30, 60)
    removed = patch(replaced.json['row_version'], None, remove_image='true')
    assert removed.status_code == 200
    assert removed.json['link'] is None and not removed.json['has_image']
    assert client.get(image_path, base_url=ORIGIN).status_code == 404


@pytest.mark.parametrize("guest_type,name", [("service", "TensorCore Control Center"), ("container", "FaceID")])
def test_application_hosting_moves_and_removes_only_manual_hosting(api, monkeypatch, guest_type, name):
    s = api.s
    client = api.login('isolated')
    guest = s.rid
    network, tensor, vm = (uuid4() for _ in range(3))
    path = f'/api/v1/inventory/resources/{guest}'
    headers = {'Origin': ORIGIN, 'X-CSRF-Token': csrf(client)}
    with s.pg.admin.begin() as c:
        sql(c, "UPDATE inventory.resources SET resource_type=:kind,display_name=:name WHERE id=:id",
            kind=guest_type, name=name, id=guest)
        for rid, host_name, host_type in [(network, 'ppmatrix', 'network'), (tensor, 'TensorCore', 'physical_host'),
                                          (vm, 'VM DEV', 'virtual_machine')]:
            sql(c, """INSERT INTO inventory.resources
                (id,resource_type,display_name,attributes,administrative_state,created_at,updated_at,row_version)
                VALUES (:id,:kind,:name,'{}','active',now(),now(),1)""", id=rid, kind=host_type, name=host_name)
        for source, target, kind, origin in [(guest, network, 'connected_to', 'manual'),
                                              (tensor, network, 'connected_to', 'manual'),
                                              (tensor, vm, 'hosts', 'proxmox')]:
            sql(c, """INSERT INTO inventory.resource_relations
                (id,source_resource_id,target_resource_id,relation_type,source_type,valid_from)
                VALUES(gen_random_uuid(),:source,:target,:kind,:origin,now())""",
                source=source, target=target, kind=kind, origin=origin)
    grant_inventory_map(s.pg.settings, proxmox_import=True)

    def get(endpoint):
        response = client.get(endpoint, base_url=ORIGIN)
        assert response.status_code == 200, response.json
        return response.json

    def save(host, version):
        return client.patch(path, base_url=ORIGIN, headers=headers,
                            json=dict(resource_type=guest_type, display_name=name,
                                      description=None, administrative_state='active', row_version=version,
                                      hosted_on=str(host) if host else None))

    def edge(parent, child, kind):
        return dict(parent_id=str(parent), child_id=str(child), relation_type=kind)

    options = get(path + '/hosting')
    assert options['editable'] and options['current'] == []
    assert {host['id'] for host in options['options']} == {str(tensor), str(vm)}
    assert save(guest, 1).status_code == save(network, 1).status_code == 400
    assert client.patch(path, base_url=ORIGIN, json={'hosted_on': str(tensor)}).status_code == 403
    access = api.app.extensions['inventory'].access
    with monkeypatch.context() as patch:
        patch.setattr(access, 'read_scope', lambda _: Resource.id != tensor)
        assert save(tensor, 1).status_code == 400
        assert [host['id'] for host in get(path + '/hosting')['options']] == [str(vm)]
        patch.setattr(access, 'update_scope', lambda _: None)
        assert save(vm, 1).status_code == 403
        assert client.get(path + '/hosting', base_url=ORIGIN).status_code == 403

    first = save(tensor, 1)
    assert first.status_code == 200, first.json
    assert save(vm, 1).status_code == 409
    items = get(path + '/hosts')['items']
    assert [host['id'] for host in items] == [str(tensor)]
    assert items[0]['managed_by_proxmox'] is False
    reopened = get(path + '/hosting')
    assert reopened['editable'] and [host['id'] for host in reopened['current']] == [str(tensor)]
    with monkeypatch.context() as patch:
        patch.setattr(access, 'read_scope', lambda _: Resource.id != tensor)
        assert not get(path + '/hosting')['editable']
        assert save(None, 2).status_code == 409
    assert edge(tensor, guest, 'hosts') in get('/api/v1/inventory/map')['edges']

    with s.pg.admin.begin() as c:
        # A future outgoing link can make a proposed host a descendant.
        conflict = sql(c, """INSERT INTO inventory.resource_relations
            (id,source_resource_id,target_resource_id,relation_type,source_type,valid_from)
            VALUES(gen_random_uuid(),:guest,:vm,'hosts','manual',now()+interval '1 day') RETURNING id""",
            guest=guest, vm=vm).scalar_one()
    assert save(vm, 2).json['error']['code'] == 'hosting_cycle'
    assert get(path)['row_version'] == 2
    with s.pg.admin.begin() as c:
        sql(c, 'DELETE FROM inventory.resource_relations WHERE id=:id', id=conflict)

    moved = save(vm, 2)
    assert moved.status_code == 200, moved.json
    assert [host['id'] for host in get(path + '/hosts')['items']] == [str(vm)]
    removed = save(None, 3)
    assert removed.status_code == 200, removed.json
    assert get(path + '/hosts')['items'] == []
    edges = get('/api/v1/inventory/map')['edges']
    assert len(edges) == 3
    assert edge(network, guest, 'connected_to') in edges
    assert edge(network, tensor, 'connected_to') in edges
    assert edge(tensor, vm, 'hosts') in edges
    with s.pg.admin.begin() as c:
        assert sql(c, """SELECT count(*), count(valid_until) FROM inventory.resource_relations
            WHERE target_resource_id=:guest AND relation_type='hosts'""", guest=guest).one() == (2, 2)
        sql(c, """INSERT INTO inventory.resource_relations
            (id,source_resource_id,target_resource_id,relation_type,source_type,valid_from)
            VALUES(gen_random_uuid(),:vm,:guest,'hosts','proxmox',now())""", vm=vm, guest=guest)
    assert not get(path + '/hosting')['editable']
    assert save(None, 4).status_code == 409
    items = get(path + '/hosts')['items']
    assert [host['id'] for host in items] == [str(vm)]
    assert items[0]['managed_by_proxmox'] is True
