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
