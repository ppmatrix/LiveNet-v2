CREATE OR REPLACE FUNCTION network_control.read_discovery_policy(p_namespace text)
RETURNS jsonb LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path=pg_catalog AS $$
BEGIN
 PERFORM network_control._domain('discovery');
 RETURN (SELECT policy->'$discovery_portal'->p_namespace FROM network_control.control WHERE id=1);
END $$;

CREATE OR REPLACE FUNCTION network_control.save_discovery_policy(p_actor uuid,p_namespace text,p_policy jsonb)
RETURNS void LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE c network_control.control%ROWTYPE; network text; ports jsonb; port jsonb; subnet cidr;
BEGIN
 PERFORM network_control._domain('discovery');
 IF NOT EXISTS(SELECT FROM security.local_users u JOIN security.global_role_grants g ON g.user_id=u.id
   WHERE u.id=p_actor AND u.status='active' AND g.role='security_admin' AND g.scope_type='global' AND g.scope_id IS NULL)
 THEN RAISE EXCEPTION 'DISCOVERY_POLICY_FORBIDDEN' USING ERRCODE='42501'; END IF;
 PERFORM pg_advisory_xact_lock(701030112);
 PERFORM pg_advisory_xact_lock(701030115);
 SELECT * INTO STRICT c FROM network_control.control WHERE id=1 FOR UPDATE;
 IF EXISTS(SELECT FROM discovery.jobs WHERE status IN ('queued','running','cancelling'))
 OR EXISTS(SELECT FROM network_control.operations WHERE domain='discovery' AND status IN ('reserved','in_flight','uncertain'))
 THEN RAISE EXCEPTION 'DISCOVERY_POLICY_BUSY'; END IF;
 IF p_namespace IS NULL OR p_namespace !~ '^[a-z0-9][a-z0-9._:-]{0,254}$' OR NOT (c.policy ? p_namespace)
 OR p_policy->>'network_namespace' IS DISTINCT FROM p_namespace
 OR jsonb_typeof(p_policy->'network_ports') IS DISTINCT FROM 'object'
 OR (SELECT count(*) FROM jsonb_object_keys(p_policy->'network_ports')) NOT BETWEEN 1 AND 32
 OR NOT COALESCE((p_policy->>'concurrency')::integer BETWEEN 1 AND 3
   AND (p_policy->>'max_targets')::integer BETWEEN 1 AND 256
   AND (p_policy->>'max_jobs')::integer BETWEEN 1 AND 4
   AND (p_policy->>'target_timeout')::numeric BETWEEN 0.1 AND 5
   AND (p_policy->>'job_timeout')::numeric BETWEEN 0.1 AND 300,false)
 THEN RAISE EXCEPTION 'DISCOVERY_POLICY_INVALID'; END IF;
 FOR network,ports IN SELECT * FROM jsonb_each(p_policy->'network_ports') LOOP
   subnet:=network::cidr;
   IF NOT (subnet <<= '10.0.0.0/8'::cidr OR subnet <<= '172.16.0.0/12'::cidr OR subnet <<= '192.168.0.0/16'::cidr)
   OR jsonb_typeof(ports) IS DISTINCT FROM 'array' OR jsonb_array_length(ports) NOT BETWEEN 1 AND 6
   THEN RAISE EXCEPTION 'DISCOVERY_POLICY_INVALID'; END IF;
   FOR port IN SELECT * FROM jsonb_array_elements(ports) LOOP
     IF jsonb_typeof(port)<>'number' OR NOT ((port::text)::integer BETWEEN 1 AND 65535)
     THEN RAISE EXCEPTION 'DISCOVERY_POLICY_INVALID'; END IF;
   END LOOP;
 END LOOP;
 UPDATE network_control.control SET policy=jsonb_set(c.policy, ARRAY['$discovery_portal'],
     COALESCE(c.policy->'$discovery_portal','{}'::jsonb)||jsonb_build_object(p_namespace,p_policy)) WHERE id=1;
 INSERT INTO audit.events(id,occurred_at,actor_type,actor_id,action,entity_type,entity_id,outcome,changes,context)
 VALUES(gen_random_uuid(),clock_timestamp(),'user',p_actor,'discovery.policy.updated','discovery.policy',
     NULL,'success',jsonb_build_object('before',c.policy->'$discovery_portal'->p_namespace,'after',p_policy),'{}');
END $$;

CREATE OR REPLACE FUNCTION network_control._discovery_allowed(p_namespace text,p_ip inet,p_port integer,p_job uuid)
RETURNS boolean LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog AS $$
 SELECT CASE WHEN saved.value IS NULL
   THEN network_control._allowed(p_namespace,p_ip,p_port)
   ELSE NOT c.paused AND family(p_ip)=4 AND masklen(p_ip)=32
     AND (p_ip <<= '10.0.0.0/8'::inet OR p_ip <<= '172.16.0.0/12'::inet OR p_ip <<= '192.168.0.0/16'::inet) AND
     EXISTS(SELECT FROM discovery.jobs j
       CROSS JOIN LATERAL jsonb_each(saved.value->'network_ports') n(cidr,ports)
       WHERE j.id=p_job AND j.status='running' AND j.policy->>'network_namespace'=p_namespace
       AND j.policy->'networks' @> jsonb_build_array(n.cidr) AND j.policy->'ports' @> jsonb_build_array(p_port)
       AND n.ports @> jsonb_build_array(p_port) AND p_ip <<= n.cidr::inet
       AND (masklen(n.cidr::inet)>=31 OR (p_ip<>network(n.cidr::inet)::inet AND p_ip<>broadcast(n.cidr::inet))))
   END
 FROM network_control.control c
 CROSS JOIN LATERAL (SELECT c.policy->'$discovery_portal'->p_namespace) saved(value)
 WHERE c.id=1
$$;
