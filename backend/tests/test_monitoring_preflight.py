"""Read-only preparation evidence; no services, application startup or probes."""
from copy import deepcopy
from pathlib import Path
from uuid import uuid4
import ast

import pytest
from sqlalchemy import create_engine,event,text
from sqlalchemy.engine import URL
from sqlalchemy.pool import NullPool
from installation import Refused
from installation.monitoring_preflight import inspect,BEFORE,AFTER,AFTER_DEV
from test_monitoring_storage import pg,store,sql,create,enable,leader,claim,WORKER
from test_discovery import prohibit_real_detection_sockets


def collect(s,**kw):
    with s.pg.admin.connect() as c:
        return inspect(c,expected_database='mon_disp_storage_test',expected_sid=s.pg.settings.values['database']['system_identifier'],
                       expected_revisions=kw.pop('expected_revisions',AFTER),runtime_role='mon_test_runtime',**kw)


def test_inspector_is_read_only_and_preserves_every_row(store):
    s=store;before=collect(s);seen=[]
    def capture(conn,cursor,statement,params,context,many):
        seen.append(statement.strip().split()[0].upper())
    event.listen(s.pg.admin,'before_cursor_execute',capture)
    try:after=collect(s)
    finally:event.remove(s.pg.admin,'before_cursor_execute',capture)
    assert set(seen)<={'SET','SELECT'}
    assert before['counts']==after['counts'] and before['fingerprints']==after['fingerprints']
    assert after['read_only'] and after['state']=='OBSERVED' and after['pending_gates']
    assert 'host_processes_and_sockets' in after['pending_gates']
    assert after['enabled_checks']==0 and after['public_execute_count']==0
    assert not any('password' in str(key) or 'token' in str(key) for key in after)


@pytest.mark.parametrize(('wrong_field', 'wrong_value', 'reason'), [
    ('database', 'wrong_target', 'WRONG_DATABASE'),
    ('sid', '1', 'WRONG_DATABASE'),
    ('principal', 'wrong_principal', 'WRONG_PRINCIPAL'),
])
def test_identity_mismatch_is_refused_before_reading_domain(store, wrong_field, wrong_value, reason):
    s=store;seen=[]
    identity=dict(database='mon_disp_storage_test',sid=s.pg.settings.values['database']['system_identifier'],
                  principal='mon_test_admin')
    identity[wrong_field]=wrong_value
    def capture(conn,cursor,statement,params,context,many):seen.append(statement)
    event.listen(s.pg.admin,'before_cursor_execute',capture)
    try:
        with s.pg.admin.connect() as c:
            with pytest.raises(Refused,match=reason):
                inspect(c,expected_database=identity['database'],expected_sid=identity['sid'],
                        expected_revisions=AFTER,runtime_role='mon_test_runtime',
                        expected_principal=identity['principal'])
    finally:event.remove(s.pg.admin,'before_cursor_execute',capture)
    assert not any('FROM inventory.' in q or 'FROM discovery.' in q for q in seen)


def test_enabled_or_uncertain_blocks_without_recovery(store):
    s=store;check=create(s)['id'];enable(s,check);owner=leader(s);_,run,operation=claim(s,owner,check)
    s.call('network_control.mark_uncertain',op=operation,i=owner.id,_role=WORKER)
    first=collect(s);second=collect(s)
    assert first['state']=='BLOCKED' and first['enabled_checks']==1
    assert first['network_states']=={'uncertain':1}
    assert first['fingerprints']==second['fingerprints']
    with s.pg.admin.connect() as c:assert sql(c,'SELECT status FROM network_control.operations').scalar_one()=='uncertain'


def test_revision_mismatch_and_autocommit_are_not_silently_repaired(store):
    report=collect(store,expected_revisions=BEFORE)
    assert report['state']=='BLOCKED' and report['checks']['revisions_match'] is False
    with store.pg.admin.connect().execution_options(isolation_level='AUTOCOMMIT') as c:
        with pytest.raises(Refused,match='NEW_TRANSACTION'):
            inspect(c,expected_database='mon_disp_storage_test',expected_sid='1',expected_revisions=BEFORE,runtime_role='mon_test_runtime')


@pytest.mark.parametrize('profile', [
    {'application': BEFORE['application'], 'security': AFTER_DEV['security']},
    {'application': AFTER_DEV['application'], 'security': 'future_security_revision'},
])
def test_unknown_profile_is_refused(store, profile):
    with pytest.raises(Refused, match='PREFLIGHT_UNKNOWN_PROFILE'):
        collect(store, expected_revisions=profile)


@pytest.mark.parametrize('observed', [
    {'application': BEFORE['application'], 'security': AFTER_DEV['security']},
    {'application': AFTER_DEV['application'], 'security': 'future_security_revision'},
    AFTER,
])
def test_after_dev_blocks_unexpected_observed_revisions(store, observed):
    def set_revisions(pair):
        with store.pg.admin.begin() as c:
            sql(c, 'UPDATE public.alembic_version SET version_num=:revision', revision=pair['application'])
            sql(c, 'UPDATE public.alembic_security_version SET version_num=:revision', revision=pair['security'])

    set_revisions(observed)
    try:
        report = collect(store, expected_revisions=AFTER_DEV)
        assert report['state'] == 'BLOCKED'
        assert report['checks']['revisions_match'] is False
        assert report['revisions'] == observed
    finally:
        set_revisions(AFTER)


def test_migration_order_and_downgrade_refusal_remain_explicit():
    from installation.monitoring_storage import TARGETS
    from installation import APPLICATION_TARGET,SECURITY_TARGET
    assert list(TARGETS.items())==list(AFTER.items())
    assert (APPLICATION_TARGET,SECURITY_TARGET)==('d002a01a7230','b12b01a7230')
    root=Path(__file__).resolve().parents[1]
    for relative,parent in [('installation/versions/d003a01a7230_monitoring_storage.py','d002a01a7230'),('installation/security_versions/b12c01a7230_monitoring_roles.py','b12b01a7230')]:
        tree=ast.parse((root/relative).read_text())
        values={n.targets[0].id:ast.literal_eval(n.value) for n in tree.body if isinstance(n,ast.Assign)}
        assert values['down_revision']==parent
        downgrade=next(n for n in tree.body if isinstance(n,ast.FunctionDef) and n.name=='downgrade')
        assert any(isinstance(n,ast.Raise) for n in ast.walk(downgrade))


def test_before_profile_on_real_baseline_without_monitoring_tables(pg,tmp_path):
    from installation.config import Settings
    from installation.runner import migrate,identity
    values=deepcopy(pg.settings.values);values['database']['name']='mon_preflight_before';values['state_dir']=str(tmp_path/'journal')
    settings=Settings(values)
    boot=create_engine(URL.create('postgresql+psycopg',username='mon_test_admin',host=str(pg.sock),database='postgres'),poolclass=NullPool,hide_parameters=True)
    with boot.connect().execution_options(isolation_level='AUTOCOMMIT') as c:
        assert Path(sql(c,'SHOW data_directory').scalar_one())==pg.data
        c.exec_driver_sql('CREATE DATABASE mon_preflight_before')
    boot.dispose()
    with settings.connect('admin') as c:
        identity(c,settings,'admin')
        c.exec_driver_sql('REVOKE CREATE,TEMP ON DATABASE mon_preflight_before FROM PUBLIC')
        c.exec_driver_sql('REVOKE CREATE ON SCHEMA public FROM PUBLIC')
        c.exec_driver_sql('GRANT USAGE,CREATE ON SCHEMA public TO mon_test_migrator')
        c.exec_driver_sql('CREATE EXTENSION btree_gist WITH SCHEMA public')
        for schema in ('inventory','audit','security','discovery'):c.exec_driver_sql('CREATE SCHEMA '+schema+' AUTHORIZATION mon_test_migrator')
        c.commit()
    migrate(settings,expected_application='base',expected_security='base')
    with settings.connect('admin') as c:
        report=inspect(c,expected_database='mon_preflight_before',expected_sid=values['database']['system_identifier'],expected_revisions=BEFORE,runtime_role='mon_test_runtime')
    assert report['checks']['revisions_match'] and report['checks']['schema_profile_matches']
    assert not any(report['monitoring_tables_present'].values())
    # Cluster-wide technical roles belong to pg's OTHER disposable database.
    # The collector must expose that conflict, never reuse/drop them implicitly.
    assert report['state']=='BLOCKED' and not report['checks']['new_principals_absent']


def test_existing_inv_id_close_is_proven_incompatible_after_d003(store):
    from sqlalchemy.orm import sessionmaker
    from sqlalchemy import true
    from sqlalchemy.exc import DBAPIError
    from app.inventory import identifiers
    from app.inventory.access import InventoryIdentity
    s=store;before=collect(s)
    with pytest.raises(DBAPIError,match='NETWORK_C2_REQUIRED'):
        with s.pg.admin.connect() as c:
            with sessionmaker(bind=c).begin() as session:
                identifiers.close(session,s.rid,s.identifier,{'row_version':1},InventoryIdentity(s.actor),true())
    after=collect(s)
    assert before['fingerprints']==after['fingerprints']
    assert before['counts']==after['counts']
