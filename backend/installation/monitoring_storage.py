"""Explicit opt-in MON-DISP-01 storage installer; never called by serve/install.

The existing standard targets stay d002/b12b. This module has no import-time I/O.
All calls require identity-pinned Settings and a separately authorized caller.
"""
from pathlib import Path
import os
from alembic import command
from sqlalchemy import text
from installation import STANDARD_ATTR,require
from installation.runner import identity,locked,script_config,StandardScope,Journal,validate_tables

TARGETS=dict(application='d003a01a7230',security='b12c01a7230')
BASELINE=dict(application='d002a01a7230',security='b12b01a7230')
WORKER='livenet_monitoring_worker'
OWNERS=('livenet_monitoring_functions','livenet_network_functions')
RUNTIME_FUNCTIONS={'_register_instance','create_check','edit_check','set_enabled','read_state','register_instance','reserve_operation','start_operation','close_operation','mark_uncertain','begin_identifier_close','finish_identifier_close','inspect_operation','inspect_identifier','inspect_instance','http_command','check_view','runtime_contract','rollback_clear','identifier_state'}
WORKER_FUNCTIONS={'_register_instance','register_instance','claim_occurrence','start_operation','complete_run','close_operation','mark_uncertain','read_state','inspect_operation','inspect_instance','scheduler_snapshot','storage_identity','retire_instance','confirm_retired'}
ADMIN_FUNCTIONS={'recover_abandoned','inspect_recovery'}


def prepare_storage(settings):
    """Administrative preparation only. Worker remains NOLOGIN without credentials."""
    with settings.connect('admin') as c:
        identity(c,settings,'admin');q=c.dialect.identifier_preparer.quote
        for role in (*OWNERS,WORKER):
            require(c.execute(text('SELECT count(*) FROM pg_roles WHERE rolname=:r'),dict(r=role)).scalar_one()==0,'MON_ROLE_ALREADY_EXISTS')
            c.exec_driver_sql('CREATE ROLE '+q(role)+' NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS NOINHERIT')
        for schema in ('monitoring','network_control'):
            c.exec_driver_sql('CREATE SCHEMA '+q(schema)+' AUTHORIZATION '+q(settings.values['roles']['migrator']))
            c.exec_driver_sql('REVOKE ALL ON SCHEMA '+q(schema)+' FROM PUBLIC')
        c.commit()


def storage_revisions(c):
    return dict(application=c.execute(text('SELECT version_num FROM public.alembic_version')).scalar_one(),security=c.execute(text('SELECT version_num FROM public.alembic_security_version')).scalar_one())


def validate_storage(c):
    # Validate the unchanged historical schemas separately, without altering ledgers.
    validate_tables(c,BASELINE)
    from app.core.models import Base
    from app.monitoring import models
    from app.network_control import models as network
    expected={(t.schema,t.name) for t in Base.metadata.tables.values() if t.schema in ('monitoring','network_control')}
    found=set(c.execute(text("SELECT n.nspname,c.relname FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace WHERE n.nspname IN ('monitoring','network_control') AND c.relkind IN ('r','p','v','m','f')")))
    require(found==expected,'MON_CATALOG_MISMATCH')
    require(storage_revisions(c)==TARGETS,'MON_REVISION_MISMATCH')


def migrate_storage(settings):
    journal=Journal(settings);require(not journal.marker.exists(),'RECONCILE_PREVIOUS_OPERATION_FIRST')
    with locked(settings,'migrator') as (c,target):
        tx=c.begin();record=None;sent=False
        try:
            require(storage_revisions(c)==BASELINE,'MON_WRONG_SOURCE_REVISION')
            validate_tables(c,BASELINE)
            record=journal.begin('monitoring-storage',target,BASELINE,TARGETS)
            for chain,target_revision in TARGETS.items():
                cfg=script_config(chain)
                if chain=='security':
                    cfg.set_main_option('version_locations',str(Path(__file__).parents[1]/'security_migrations/versions')+os.pathsep+str(Path(__file__).parent/'security_versions'))
                cfg.attributes.update(connection=c,standard_chain=chain)
                scope=StandardScope(c,tx,settings,chain);cfg.attributes[STANDARD_ATTR]=scope
                command.upgrade(cfg,target_revision)
                scope.assert_bound(c)
            validate_storage(c)
            journal.finish(record,'COMMIT_INTENT');sent=True;tx.commit()
            with settings.connect('migrator') as fresh:
                identity(fresh,settings,'migrator');validate_storage(fresh)
            journal.finish(record,'CONFIRMED')
            return dict(state='CONFIRMED',revisions=dict(TARGETS))
        except BaseException as exc:
            if tx.is_active:tx.rollback()
            if record is not None:
                record['exception_class']=type(exc).__name__;journal.finish(record,'UNKNOWN' if sent else 'ROLLBACK_REPORTED')
            raise


def configure_storage_privileges(settings):
    """Only MON schemas/function owners; never invokes the generic runtime grant."""
    with settings.connect('admin') as c:
        identity(c,settings,'admin');validate_storage(c);q=c.dialect.identifier_preparer.quote
        runtime=settings.values['roles']['runtime'];admin=settings.values['roles']['admin']
        for role in (*OWNERS,WORKER):
            flags=c.execute(text('SELECT rolcanlogin OR rolsuper OR rolcreatedb OR rolcreaterole OR rolreplication OR rolbypassrls OR EXISTS(SELECT FROM pg_auth_members WHERE member=r.oid) FROM pg_roles r WHERE rolname=:r'),dict(r=role)).scalar_one()
            require(flags is False,'MON_PRINCIPAL_EXCESS_POWER')
        row=c.execute(text("SELECT paused,runtime_role,worker_role,admin_role FROM network_control.control WHERE id=1")).one()
        require(tuple(row)==(True,runtime,WORKER,admin),'MON_PAUSED_BINDINGS_REQUIRED')
        mon,net=map(q,OWNERS)
        c.exec_driver_sql('GRANT USAGE ON SCHEMA network_control TO '+q(admin))
        for owner in OWNERS:
            c.exec_driver_sql('GRANT USAGE ON SCHEMA monitoring,network_control,inventory TO '+q(owner))
        mutable={
            'checks':'current_revision,row_version,enabled,authorization_generation,updated_at,blocked_reason',
            'schedule':'generation,anchor_at,next_due_at,next_sequence,last_slot',
            'runs':'status,started_at,finished_at',
            'states':'generation,confirmed_state,failure_count,success_count,last_processed_sequence,last_result_id,last_eligible_completed_at,updated_at',
        }
        for table,columns in mutable.items():
            c.exec_driver_sql('GRANT SELECT,INSERT ON monitoring.'+q(table)+' TO '+mon)
            c.exec_driver_sql('GRANT UPDATE('+columns+') ON monitoring.'+q(table)+' TO '+mon)
        for table in ('check_versions','results','transitions','command_receipts'):
            c.exec_driver_sql('GRANT SELECT,INSERT ON monitoring.'+q(table)+' TO '+mon)
        c.exec_driver_sql('GRANT SELECT ON network_control.instances,network_control.control,network_control.identifier_barriers,network_control.operations TO '+mon)
        c.exec_driver_sql('GRANT UPDATE(status,closed_at,closure_proof) ON network_control.operations TO '+mon)
        c.exec_driver_sql('GRANT SELECT(id,administrative_state,archived_at) ON inventory.resources TO '+mon)
        c.exec_driver_sql('GRANT SELECT(id,valid_from,valid_until) ON inventory.resource_identifiers TO '+mon)
        c.exec_driver_sql('GRANT SELECT ON monitoring.checks,monitoring.check_versions,monitoring.runs,monitoring.states TO '+net)
        c.exec_driver_sql('GRANT UPDATE(last_processed_sequence) ON monitoring.states TO '+net)
        c.exec_driver_sql('GRANT UPDATE(row_version) ON monitoring.checks TO '+net)
        c.exec_driver_sql('GRANT UPDATE(status,started_at,finished_at) ON monitoring.runs TO '+net)
        c.exec_driver_sql('GRANT SELECT ON network_control.control TO '+net)
        c.exec_driver_sql('GRANT USAGE ON SCHEMA public TO '+net)
        c.exec_driver_sql('GRANT SELECT ON public.alembic_version,public.alembic_security_version TO '+net)
        c.exec_driver_sql('GRANT EXECUTE ON FUNCTION pg_catalog.pg_control_system() TO '+net)
        c.exec_driver_sql('GRANT SELECT(id,operation_id) ON monitoring.results TO '+net)
        for table,columns in (('instances','status'),('identifier_barriers','generation,status,intent_id,actor_id,closing_at,closed_at,event_id'),('operations','status,started_at,closed_at,closure_proof')):
            c.exec_driver_sql('GRANT SELECT,INSERT ON network_control.'+q(table)+' TO '+net)
            c.exec_driver_sql('GRANT UPDATE('+columns+') ON network_control.'+q(table)+' TO '+net)
        c.exec_driver_sql('GRANT SELECT,INSERT ON network_control.recovery_receipts TO '+net)
        c.exec_driver_sql('GRANT SELECT ON inventory.resources,inventory.resource_identifiers TO '+net)
        c.exec_driver_sql('GRANT UPDATE(row_version,updated_at) ON inventory.resources TO '+net)
        c.exec_driver_sql('GRANT UPDATE(valid_until,updated_at) ON inventory.resource_identifiers TO '+net)
        c.exec_driver_sql('GRANT USAGE ON SCHEMA discovery,audit,security TO '+net)
        c.exec_driver_sql('GRANT SELECT(id,status,policy) ON discovery.jobs TO '+net)
        c.exec_driver_sql('GRANT SELECT(id,status) ON security.local_users TO '+net)
        c.exec_driver_sql('GRANT SELECT(user_id,role,scope_type,scope_id) ON security.global_role_grants TO '+net)
        c.exec_driver_sql('GRANT INSERT ON audit.events TO '+net)
        funcs=list(c.execute(text("SELECT n.nspname schema,p.proname name,pg_get_function_identity_arguments(p.oid) args FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace WHERE n.nspname IN ('monitoring','network_control')")).mappings())
        for f in funcs:
            signature=q(f['schema'])+'.'+q(f['name'])+'('+f['args']+')'
            owner=OWNERS[0] if f['schema']=='monitoring' else OWNERS[1]
            c.exec_driver_sql('ALTER FUNCTION '+signature+' OWNER TO '+q(owner))
            c.exec_driver_sql('REVOKE ALL ON FUNCTION '+signature+' FROM PUBLIC')
            c.exec_driver_sql('GRANT EXECUTE ON FUNCTION '+signature+' TO '+','.join(q(x) for x in OWNERS))
            for role,names in ((runtime,RUNTIME_FUNCTIONS),(WORKER,WORKER_FUNCTIONS),(admin,ADMIN_FUNCTIONS)):
                if f['name'] in names:c.exec_driver_sql('GRANT EXECUTE ON FUNCTION '+signature+' TO '+q(role))
        for role in (runtime,WORKER):
            c.exec_driver_sql('GRANT USAGE ON SCHEMA monitoring,network_control TO '+q(role))
            for table in ('checks','check_versions','schedule','runs','results','states','transitions'):
                c.exec_driver_sql('GRANT SELECT ON monitoring.'+q(table)+' TO '+q(role))
        c.exec_driver_sql('GRANT USAGE ON SCHEMA inventory TO '+q(WORKER))
        c.exec_driver_sql('GRANT SELECT(id,resource_id,identifier_type,normalized_value,namespace,valid_from,valid_until) ON inventory.resource_identifiers TO '+q(WORKER))
        c.exec_driver_sql('GRANT SELECT(id,administrative_state,archived_at) ON inventory.resources TO '+q(WORKER))
        c.commit()


def reconcile_storage(settings):
    """Explicit administrative journal reconciliation; never repeats DDL or network."""
    import json
    journal=Journal(settings);require(journal.marker.is_file(),'NO_PENDING_RECONCILIATION')
    record=json.loads(journal.marker.read_text())
    require(record['kind']=='monitoring-storage','MON_WRONG_JOURNAL_KIND')
    with locked(settings,'admin') as (c,target):
        require(record['database']==target['database'] and record['system_identifier']==target['sid'],'MON_WRONG_RECONCILIATION_TARGET')
        active=c.execute(text('SELECT count(*) FROM pg_stat_activity WHERE pid=:p AND backend_start::text=:s'),dict(p=record['backend_pid'],s=record['backend_start'])).scalar_one()
        require(active==0,'MON_ORIGINAL_SESSION_PRESENT')
        state=storage_revisions(c)
        if state==TARGETS:
            validate_storage(c);outcome='RECONCILED_COMMITTED'
        elif state==BASELINE:
            validate_tables(c,BASELINE)
            require(c.execute(text("SELECT count(*) FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace WHERE n.nspname IN ('monitoring','network_control') AND c.relkind IN ('r','p','v','m','f')")).scalar_one()==0,'MON_PARTIAL_SCHEMA')
            outcome='RECONCILED_ROLLED_BACK'
        else:raise ValueError('MON_PARTIAL_OR_UNEXPECTED_REVISIONS')
        journal.finish(record,outcome)
        return dict(state=outcome,revisions=state)
