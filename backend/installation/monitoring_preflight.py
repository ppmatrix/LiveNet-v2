"""Read-only evidence collector, never a deployment/readiness controller.

Caller supplies an already selected PostgreSQL connection and explicit identity.
No Settings/private files/application/worker initialization, writes or explicit
advisory/row locks. Ordinary SELECT relation locks remain PostgreSQL semantics.
"""
from sqlalchemy import text
from installation import require

TABLES = {
    'resources':'inventory.resources', 'identifiers':'inventory.resource_identifiers',
    'jobs':'discovery.jobs', 'observations':'discovery.observations',
    'decisions':'discovery.decisions', 'audit':'audit.events',
}
NEW_TABLES = (
    'monitoring.checks','monitoring.check_versions','monitoring.schedule','monitoring.runs',
    'monitoring.results','monitoring.states','monitoring.transitions','monitoring.command_receipts',
    'network_control.control','network_control.instances','network_control.operations',
    'network_control.identifier_barriers','network_control.recovery_receipts',
)
BEFORE = {'application':'d002a01a7230','security':'b12b01a7230'}
AFTER = {'application':'d003a01a7230','security':'b12c01a7230'}
AFTER_DEV = {'application':'d003a01a7230','security':'b12d01a7230'}
OWNERS = ('livenet_monitoring_functions','livenet_network_functions')


def inspect(connection, *, expected_database, expected_sid, expected_revisions,
            runtime_role, worker_role='livenet_monitoring_worker', expected_principal=None):
    """Evidence only. OBSERVED is NOT READY; non-DB gates always remain pending.

    Elevated read-only catalog access is needed for SID and backend metadata.
    Identity mismatch raises a fixed code before reading application rows. An
    existing transaction or AUTOCOMMIT is refused, not silently reconfigured.
    """
    require(connection.dialect.name=='postgresql','PREFLIGHT_POSTGRESQL_REQUIRED')
    require(not connection.in_transaction() and not connection.connection.driver_connection.autocommit,
            'PREFLIGHT_NEW_TRANSACTION_REQUIRED')
    require(expected_revisions in (BEFORE,AFTER,AFTER_DEV),'PREFLIGHT_UNKNOWN_PROFILE')
    with connection.begin():
        connection.execute(text('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY'))
        connection.execute(text("SET LOCAL statement_timeout='5s'"))
        connection.execute(text("SET LOCAL lock_timeout='1s'"))
        connection.execute(text("SET LOCAL idle_in_transaction_session_timeout='5s'"))
        connection.execute(text("SET LOCAL TIME ZONE 'UTC'"))
        observed=connection.execute(text("SELECT current_database() AS database,(pg_control_system()).system_identifier::text AS sid,current_user::text AS principal,current_setting('transaction_read_only') AS read_only,transaction_timestamp() AS utc")).mappings().one()
        require(observed['database']==expected_database and observed['sid']==str(expected_sid),'PREFLIGHT_WRONG_DATABASE')
        require(expected_principal is None or observed['principal']==expected_principal,'PREFLIGHT_WRONG_PRINCIPAL')
        require(observed['read_only']=='on','PREFLIGHT_NOT_READ_ONLY')
        revisions=dict(application=connection.execute(text('SELECT version_num FROM public.alembic_version')).scalar_one(),
                       security=connection.execute(text('SELECT version_num FROM public.alembic_security_version')).scalar_one())
        report=dict(state='OBSERVED',read_only=True,database=observed['database'],system_identifier=observed['sid'],utc=observed['utc'].isoformat(),
                    revisions=revisions,counts={},fingerprints={},checks={},pending_gates=[
                    'host_processes_and_sockets','ce_journal_and_volatile_rights','backup_and_isolated_restore',
                    'controlled_discovery_wiring','inv_id_c1_c2_adapter','rollback_artifact',
                    'catalog_definitions_and_privileges','namespace_and_policy_approval','operational_authorization'])
        report['checks']['revisions_match']=revisions==expected_revisions
        for name,table in TABLES.items():
            # Identifiers are compile-time constants, never caller parameters.
            row=connection.execute(text("SELECT count(*) AS n,encode(sha256(convert_to(COALESCE(string_agg(to_jsonb(t)::text,E'\\n' ORDER BY id),''),'UTF8')),'hex') AS digest FROM "+table+' t')).one()
            report['counts'][name]=row.n;report['fingerprints'][name]=row.digest
        states=dict(connection.execute(text('SELECT status,count(*) FROM discovery.jobs GROUP BY status ORDER BY status')).all())
        report['discovery_jobs_by_state']=states
        report['checks']['discovery_queue_empty']=not any(states.get(k,0) for k in ('queued','running','cancelling'))
        report['checks']['discovery_states_known']=not(set(states)-{'queued','running','cancelling','cancelled','completed','interrupted','failed','timed_out'})
        mismatches=connection.execute(text('SELECT count(*) FROM discovery.jobs j WHERE j.processed<>(SELECT count(*) FROM discovery.observations o WHERE o.job_id=j.id)')).scalar_one()
        report['checks']['discovery_progress_consistent']=mismatches==0
        orphans=connection.execute(text('SELECT count(*) FROM inventory.resource_identifiers i LEFT JOIN inventory.resources r ON r.id=i.resource_id WHERE r.id IS NULL')).scalar_one()
        report['checks']['identifier_resources_consistent']=orphans==0
        report['invalid_indexes']=connection.execute(text("SELECT count(*) FROM pg_index i JOIN pg_class c ON c.oid=i.indrelid JOIN pg_namespace n ON n.oid=c.relnamespace WHERE n.nspname IN ('inventory','discovery','monitoring','network_control') AND NOT i.indisvalid")).scalar_one()
        report['unvalidated_constraints']=connection.execute(text("SELECT count(*) FROM pg_constraint c JOIN pg_namespace n ON n.oid=c.connamespace WHERE n.nspname IN ('inventory','discovery','monitoring','network_control') AND NOT c.convalidated")).scalar_one()
        report['checks']['indexes_and_constraints_valid']=report['invalid_indexes']==report['unvalidated_constraints']==0
        report['leaders']=dict(connection.execute(text("SELECT objid::bigint,count(*) FROM pg_locks WHERE locktype='advisory' AND granted AND classid::bigint=0 AND objsubid=1 AND objid::bigint IN (701030113,701030114) AND database=(SELECT oid FROM pg_database WHERE datname=current_database()) GROUP BY objid")).all())
        report['checks']['no_monitoring_leader']=report['leaders'].get(701030114,0)==0
        report['checks']['discovery_leader_unique']=report['leaders'].get(701030113,0)<=1
        report['roles']=[dict(r) for r in connection.execute(text("SELECT rolname,rolcanlogin,rolinherit,rolsuper,rolcreatedb,rolcreaterole,rolreplication,rolbypassrls,EXISTS(SELECT FROM pg_auth_members m WHERE m.member=r.oid) AS memberships FROM pg_roles r WHERE rolname IN (:runtime,:worker,:mon_owner,:net_owner) ORDER BY rolname"),dict(runtime=runtime_role,worker=worker_role,mon_owner=OWNERS[0],net_owner=OWNERS[1])).mappings()]
        names={r['rolname'] for r in report['roles']}
        report['checks']['runtime_role_exists']=runtime_role in names
        report['runtime_insert_jobs']=(connection.execute(text("SELECT has_table_privilege(:role,'discovery.jobs','INSERT')"),dict(role=runtime_role)).scalar_one() if runtime_role in names else None)
        found={name:connection.execute(text('SELECT to_regclass(:name) IS NOT NULL'),dict(name=name)).scalar_one() for name in NEW_TABLES}
        report['monitoring_tables_present']=found
        post=expected_revisions in (AFTER,AFTER_DEV)
        report['checks']['schema_profile_matches']=all(found.values()) if post else not any(found.values())
        if not post:
            report['checks']['new_principals_absent']=not bool(names & {*OWNERS,worker_role})
            # Empty schemas mean a previous preparation was already attempted;
            # do not silently repeat prepare_storage against that state.
            report['checks']['no_partial_schema_preparation']=connection.execute(text("SELECT count(*) FROM pg_namespace WHERE nspname IN ('monitoring','network_control')")).scalar_one()==0
        if post:
            report['checks']['technical_principals_present']={*OWNERS,worker_role}<=names
            report['checks']['technical_principals_safe']=all(
                not any(r[k] for k in ('rolsuper','rolcreatedb','rolcreaterole','rolreplication','rolbypassrls','memberships'))
                and not r['rolinherit'] and (r['rolname'] not in OWNERS or not r['rolcanlogin'])
                for r in report['roles'] if r['rolname'] in {*OWNERS,worker_role})
        if post and all(found.values()):
            report['constraints']=[dict(r) for r in connection.execute(text("SELECT n.nspname AS schema,c.conname,c.contype,c.convalidated,pg_get_constraintdef(c.oid) AS definition FROM pg_constraint c JOIN pg_namespace n ON n.oid=c.connamespace WHERE n.nspname IN ('inventory','monitoring','network_control') ORDER BY 1,2")).mappings()]
            report['indexes']=[dict(r) for r in connection.execute(text("SELECT n.nspname AS schema,ix.relname AS name,i.indisvalid,pg_get_indexdef(i.indexrelid) AS definition FROM pg_index i JOIN pg_class t ON t.oid=i.indrelid JOIN pg_namespace n ON n.oid=t.relnamespace JOIN pg_class ix ON ix.oid=i.indexrelid WHERE n.nspname IN ('inventory','monitoring','network_control') ORDER BY 1,2")).mappings()]
            for table in NEW_TABLES:
                row=connection.execute(text("SELECT count(*) AS n,encode(sha256(convert_to(COALESCE(string_agg(to_jsonb(t)::text,E'\\n' ORDER BY to_jsonb(t)::text),''),'UTF8')),'hex') AS digest FROM "+table+' t')).one()
                report['counts'][table]=row.n;report['fingerprints'][table]=row.digest
            report['network_states']=dict(connection.execute(text('SELECT status,count(*) FROM network_control.operations GROUP BY status')).all())
            report['checks']['no_unresolved_operations']=not any(report['network_states'].get(k,0) for k in ('reserved','in_flight','uncertain'))
            report['monitoring_runs_by_state']=dict(connection.execute(text('SELECT status,count(*) FROM monitoring.runs GROUP BY status')).all())
            report['checks']['no_active_monitoring_runs']=not any(report['monitoring_runs_by_state'].get(k,0) for k in ('admitted','running','uncertain'))
            report['enabled_checks']=connection.execute(text('SELECT count(*) FROM monitoring.checks WHERE enabled')).scalar_one()
            report['checks']['monitoring_disabled']=report['enabled_checks']==0
            report['barriers_by_state']=dict(connection.execute(text('SELECT status,count(*) FROM network_control.identifier_barriers GROUP BY status')).all())
            report['checks']['no_closing_barriers']=report['barriers_by_state'].get('closing',0)==0
            report['instances_by_state']=[dict(r) for r in connection.execute(text('SELECT domain,status,count(*) AS count FROM network_control.instances GROUP BY domain,status ORDER BY domain,status')).mappings()]
            ctl=connection.execute(text('SELECT paused,runtime_role,worker_role,admin_role FROM network_control.control WHERE id=1')).mappings().one()
            report['control']=dict(ctl)
            report['checks']['bindings_match']=ctl['runtime_role']==runtime_role and ctl['worker_role']==worker_role
            report['namespaces']=connection.execute(text('SELECT jsonb_object_keys(policy) FROM network_control.control WHERE id=1')).scalars().all()
            report['public_execute_count']=connection.execute(text("SELECT count(*) FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace WHERE n.nspname IN ('monitoring','network_control') AND has_function_privilege('public',p.oid,'EXECUTE')")).scalar_one()
            report['checks']['no_public_execute']=report['public_execute_count']==0
            bad=connection.execute(text('SELECT count(*) FROM monitoring.checks c LEFT JOIN monitoring.check_versions v ON (v.check_id,v.revision)=(c.id,c.current_revision) LEFT JOIN inventory.resource_identifiers z ON (z.id,z.resource_id)=(v.identifier_id,c.resource_id) WHERE v.check_id IS NULL OR z.id IS NULL OR v.resource_id<>c.resource_id')).scalar_one()
            report['checks']['monitoring_bindings_consistent']=bad==0
        if not all(report['checks'].values()):report['state']='BLOCKED'
    return report
