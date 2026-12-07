"""STAGING scope installation on disposable PostgreSQL; firewall plan only."""
import json
from types import SimpleNamespace
import pytest
from sqlalchemy.exc import DBAPIError
from uuid import uuid4

from installation import Refused, staging
from installation.config import Settings
from installation.discovery_portal import install_discovery_portal
from installation.monitoring_portal import install_monitoring_portal
from installation.monitoring_scope import install_scope, parse_scope
from installation.staging import egress_reference
from test_monitoring_pilot import pilot_profile
from test_monitoring_storage import enable, pg, sql, store
from test_security_rbac import migrated, migrated_policy


def test_staging_scope_preserves_discovery_and_uses_exact_pairs(migrated_policy, store, pilot_profile, monkeypatch):
    settings = Settings(store.pg.settings.values | {"environment":"STAGING"})
    legacy = {"staging":{"networks":["10.10.77.160/32"],"ports":[443]}}
    discovery = {"staging":{"network_namespace":"staging","network_ports":{"10.10.77.0/24":[22,443]}}}
    with store.pg.admin.begin() as c:
        sql(c,"UPDATE network_control.control SET policy=CAST(:policy AS jsonb)",
            policy=json.dumps(legacy | {"$discovery_portal":discovery}))
    install_discovery_portal(settings)
    install_monitoring_portal(settings)
    scope = parse_scope(["10.10.77.0/24=22","10.10.77.160/32=443"])
    targets = {uuid4():("staging","10.10.77.160",443)}
    result = install_scope(settings,"staging",scope,targets)
    assert result["state"] == "CONFIRMED"
    assert install_scope(settings,"staging",scope,targets) == result
    with store.pg.admin.connect() as c:
        assert sql(c,"SELECT policy FROM network_control.control").scalar_one() == (
            legacy | {"$discovery_portal":discovery,"$monitoring_scope":{"staging":scope}}
        )
        assert sql(c,"""SELECT network_control._monitoring_allowed('staging','10.10.77.99',22),
            network_control._monitoring_allowed('staging','10.10.77.99',443),
            network_control._monitoring_allowed('staging','10.10.77.160',443),
            network_control._monitoring_allowed('staging','10.10.77.0',22),
            network_control._monitoring_allowed('test','10.10.77.99',22),
            network_control._allowed('staging','10.10.77.99',22)""").one() == (
            True,False,True,False,False,False
        )
    with store.connect() as runtime:
        contract = sql(runtime,"SELECT network_control.runtime_contract('staging')").scalar_one()
        assert contract["binding"] == legacy["staging"] and contract["monitoring_scope"] == scope
    with store.pg.admin.begin() as c:
        sql(c,"""UPDATE inventory.resource_identifiers SET namespace='staging',
            identifier_value='10.10.77.99', normalized_value='10.10.77.99' WHERE id=:id""",id=store.identifier)
    with store.connect() as runtime, runtime.begin():
        sql(runtime,"""SELECT network_control.authorize_monitoring_target(
            :actor,:rid,:identifier,'staging','10.10.77.99',22)""",
            actor=store.actor,rid=store.rid,identifier=store.identifier)
    with pytest.raises(DBAPIError,match='MON_TARGET_OUTSIDE_SCOPE'):
        with store.connect() as runtime, runtime.begin():
            sql(runtime,"""SELECT network_control.authorize_monitoring_target(
                :actor,:rid,:identifier,'staging','10.10.77.99',443)""",
                actor=store.actor,rid=store.rid,identifier=store.identifier)
    result = store.call('monitoring.create_check',c=uuid4(),r=store.rid,a=store.actor,k=uuid4(),
                        config=json.dumps(dict(identifier_id=str(store.identifier),namespace='staging',port=22)))
    enable(store,result['id'])
    with store.pg.admin.connect() as c:
        assert sql(c,'SELECT enabled FROM monitoring.checks WHERE id=:id',id=result['id']).scalar_one()
        assert sql(c,'SELECT count(*) FROM network_control.operations').scalar_one()==0
    reference = egress_reference(997,{"host":"127.0.0.1","port":5432},targets,scope)
    assert "ip daddr 10.10.77.0/24 tcp dport 22 " in reference
    assert "ip daddr 10.10.77.160 tcp dport 443 " in reference
    assert "ip daddr 127.0.0.1 tcp dport 5432 " in reference
    assert reference.count("counter accept") == 3 and "counter drop" in reference

    # Simulate the installed worker table while exercising the real SQL transaction.
    database = {'host': '127.0.0.1', 'port': 5432}
    args = SimpleNamespace(allow=["10.10.77.0/24=22", "10.10.77.160/32=443", "10.10.77.225/32=8503"],
                           targets_file='unused', worker_user='unused')
    candidate = parse_scope(args.allow)
    expected = egress_reference(997, database, targets, candidate)
    binding = SimpleNamespace(mode='controlled', namespace='staging')
    firewall = reference
    transactions = []

    def nft(*command, source=None):
        nonlocal firewall
        if source is None:
            return firewall
        assert source == f'delete table inet {staging.EGRESS}\n{expected}\n'
        transactions.append(command[0])
        if command[0] == '-f':
            firewall = expected

    def current_scope():
        with store.pg.admin.connect() as c:
            return sql(c, "SELECT policy->'$monitoring_scope'->'staging' FROM network_control.control").scalar_one()

    monkeypatch.setattr(staging, 'egress_reference',
                        lambda uid, config, targets, scope=None: egress_reference(uid, database, targets, scope))
    monkeypatch.setattr(staging, 'load_targets', lambda _: targets)
    monkeypatch.setattr(staging.pwd, 'getpwnam', lambda _: SimpleNamespace(pw_uid=997))
    monkeypatch.setattr(staging.subprocess, 'run', lambda *a, **k: SimpleNamespace(
        stdout='MainPID=0\nControlPID=0\nActiveState=inactive\n'))
    monkeypatch.setattr(staging, 'nft', nft)

    firewall = 'unexpected table'
    with pytest.raises(Refused, match='STAGING_MONITORING_EGRESS_DIVERGED'):
        staging.configure_monitoring_scope(settings, binding, args)
    assert current_scope() == scope
    assert transactions == []

    def interrupted(*args):
        raise RuntimeError('interrupted after firewall update')

    firewall = reference
    monkeypatch.setattr(staging, 'check_egress', interrupted)
    with pytest.raises(RuntimeError, match='interrupted'):
        staging.configure_monitoring_scope(settings, binding, args)
    assert current_scope() == scope and firewall == expected
    assert transactions == ['--check', '-f']

    def check_egress(table, name):
        assert name == staging.EGRESS and table == firewall

    monkeypatch.setattr(staging, 'check_egress', check_egress)
    staging.configure_monitoring_scope(settings, binding, args)
    assert transactions == ['--check', '-f']
    assert current_scope() == candidate
    assert 'ip daddr 10.10.77.225 tcp dport 8503 ' in firewall
    with store.pg.admin.connect() as c:
        assert sql(c, """SELECT network_control._monitoring_allowed('staging','10.10.77.225',8503),
            network_control._monitoring_allowed('staging','10.10.77.226',8503),
            network_control._monitoring_allowed('staging','10.10.77.160',443),
            network_control._monitoring_allowed('staging','10.10.77.99',22)""").one() == (
            True, False, True, True
        )
