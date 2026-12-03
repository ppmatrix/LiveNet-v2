"""Map reads through the normal API and runtime role on disposable PostgreSQL."""
from uuid import uuid4

from app.inventory.models import Resource
from installation.admin import grant_inventory_map
from test_monitoring_storage import pg, sql, store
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
        {'id': str(s.rid), 'display_name': 'isolated fixture', 'resource_type': 'service'},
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
