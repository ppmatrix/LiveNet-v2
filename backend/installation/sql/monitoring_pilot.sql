-- Optional pilot profile for the original Monitoring storage. Apply only to
-- the pinned database in a separately approved maintenance window.
BEGIN;

DO $$
BEGIN
    IF to_regclass('monitoring.admission_fence') IS NOT NULL
       OR NOT has_function_privilege('livenet_monitoring_worker',
            'monitoring.claim_occurrence(uuid,uuid,uuid,uuid)', 'EXECUTE') THEN
        RAISE EXCEPTION 'MON_PILOT_REQUIRES_ORIGINAL_STORAGE_PROFILE';
    END IF;
END
$$;

CREATE FUNCTION monitoring.pilot_ready(p_host uuid)
RETURNS boolean LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog AS $$
    SELECT to_regclass('monitoring.admission_fence') IS NULL
       AND NOT has_function_privilege('livenet_monitoring_worker',
             'monitoring.claim_occurrence(uuid,uuid,uuid,uuid)', 'EXECUTE')
       AND (
           SELECT count(*) = 1
           FROM network_control.instances i
           JOIN pg_stat_activity a ON a.pid=i.backend_pid AND a.datname=current_database()
           JOIN network_control.control c ON c.id=1 AND c.runtime_role=a.usename AND NOT c.paused
           CROSS JOIN LATERAL (SELECT hashtextextended('MON/instance/'||i.id::text,0) AS key) lease
           WHERE i.domain='discovery' AND i.host_id=p_host AND i.status='ready'
             -- A legacy leader may hold 701030113. Only a registered
             -- controlled worker also holds its per-instance lock.
             AND EXISTS (SELECT FROM pg_locks l
                 WHERE l.pid=i.backend_pid AND l.database=a.datid
                   AND l.locktype='advisory' AND l.mode='ExclusiveLock' AND l.granted
                   AND l.objsubid=1 AND l.classid=0 AND l.objid=701030113)
             AND EXISTS (SELECT FROM pg_locks l
                 WHERE l.pid=i.backend_pid AND l.database=a.datid
                   AND l.locktype='advisory' AND l.mode='ExclusiveLock' AND l.granted
                   AND l.objsubid=1 AND l.classid::bigint=((lease.key>>32)&4294967295)
                   AND l.objid::bigint=(lease.key&4294967295))
       )
$$;
ALTER FUNCTION monitoring.pilot_ready(uuid) OWNER TO livenet_network_functions;
REVOKE ALL ON FUNCTION monitoring.pilot_ready(uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION monitoring.pilot_ready(uuid) TO livenet_monitoring_worker, livenet_monitoring_functions;

CREATE FUNCTION monitoring.pilot_claim(
    p_run uuid, p_operation uuid, p_instance uuid, p_check uuid,
    p_namespace text, p_ip inet, p_port integer
)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE
    owner network_control.instances%ROWTYPE;
    outcome jsonb;
BEGIN
    owner := network_control._leader(p_instance);
    IF owner.domain IS DISTINCT FROM 'monitoring' OR NOT monitoring.pilot_ready(owner.host_id) THEN
        RAISE EXCEPTION 'MON_PILOT_DISCOVERY_NOT_CONTROLLED';
    END IF;

    outcome := monitoring.claim_occurrence(p_run, p_operation, p_instance, p_check);
    -- Verify the version actually claimed, including when an edit raced with
    -- the scheduler. A mismatch rolls back both the claim and its reservation.
    IF outcome IS NOT NULL AND NOT EXISTS (
        SELECT FROM monitoring.runs r
        JOIN monitoring.check_versions v ON (v.check_id,v.revision)=(r.check_id,r.revision)
        WHERE r.id=p_run AND r.check_id=p_check
          AND v.namespace=p_namespace AND v.target_ipv4=p_ip AND v.port=p_port
    ) THEN
        RAISE EXCEPTION 'MON_PILOT_TARGET_NOT_ALLOWED';
    END IF;
    RETURN outcome;
END
$$;
ALTER FUNCTION monitoring.pilot_claim(uuid,uuid,uuid,uuid,text,inet,integer) OWNER TO livenet_monitoring_functions;
REVOKE ALL ON FUNCTION monitoring.pilot_claim(uuid,uuid,uuid,uuid,text,inet,integer) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION monitoring.pilot_claim(uuid,uuid,uuid,uuid,text,inet,integer) TO livenet_monitoring_worker;
REVOKE EXECUTE ON FUNCTION monitoring.claim_occurrence(uuid,uuid,uuid,uuid) FROM livenet_monitoring_worker;

COMMIT;
