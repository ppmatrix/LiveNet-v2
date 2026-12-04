-- Exact Monitoring targets, stored separately from both network envelopes and Discovery policy.
CREATE OR REPLACE FUNCTION network_control.monitoring_target(
 p_resource uuid,p_identifier uuid,p_namespace text,p_ip inet,p_port integer)
RETURNS boolean LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog AS $$
 SELECT COALESCE(c.policy->'$monitoring_targets'->(p_identifier::text||':'||p_port::text)
   = jsonb_build_array(p_resource,p_namespace,host(p_ip),p_port),false)
 FROM network_control.control c WHERE c.id=1
$$;

CREATE OR REPLACE FUNCTION network_control.authorize_monitoring_target(
 p_actor uuid,p_resource uuid,p_identifier uuid,p_namespace text,p_ip inet,p_port integer)
RETURNS void LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE i inventory.resource_identifiers%ROWTYPE; k text; target jsonb;
BEGIN
 PERFORM network_control._domain('discovery');
 PERFORM network_control._authorize(p_actor,'monitoring_operator');
 i:=network_control._active_identifier(p_identifier);
 IF i.resource_id IS DISTINCT FROM p_resource OR i.namespace IS DISTINCT FROM p_namespace
    OR i.normalized_value::inet IS DISTINCT FROM p_ip OR p_port IS NULL OR p_port NOT BETWEEN 1 AND 65535
    OR NOT EXISTS(SELECT FROM inventory.resources WHERE id=p_resource
                  AND administrative_state='active' AND archived_at IS NULL)
 THEN RAISE EXCEPTION 'MON_INVALID_TARGET'; END IF;
 PERFORM pg_advisory_xact_lock(701030115);
 IF (SELECT paused FROM network_control.control WHERE id=1)
 THEN RAISE EXCEPTION 'MON_TARGET_AUTHORIZATION_PAUSED'; END IF;
 IF NOT COALESCE(network_control._allowed(p_namespace,p_ip,p_port),false)
 THEN RAISE EXCEPTION 'MON_TARGET_OUTSIDE_SCOPE'; END IF;
 IF network_control.monitoring_target(p_resource,p_identifier,p_namespace,p_ip,p_port) THEN RETURN; END IF;
 k:=p_identifier::text||':'||p_port::text;
 target:=jsonb_build_array(p_resource,p_namespace,host(p_ip),p_port);
 UPDATE network_control.control SET policy=jsonb_set(policy,ARRAY['$monitoring_targets'],
  COALESCE(policy->'$monitoring_targets','{}'::jsonb)||jsonb_build_object(k,target)) WHERE id=1;
 PERFORM network_control._audit('monitoring.target.authorized',p_actor,p_resource,
  jsonb_build_object('identifier_id',p_identifier,'namespace',p_namespace,'ipv4',host(p_ip),'port',p_port));
END
$$;

CREATE OR REPLACE FUNCTION monitoring.portal_pilot_claim(
 p_run uuid,p_operation uuid,p_instance uuid,p_check uuid,p_legacy_namespace text,p_legacy_ip inet,p_legacy_port integer)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE v monitoring.check_versions%ROWTYPE; identifier uuid;
BEGIN
 PERFORM network_control._domain('monitoring');
 SELECT cv.identifier_id INTO identifier FROM monitoring.checks c JOIN monitoring.check_versions cv
   ON (cv.check_id,cv.revision)=(c.id,c.current_revision) WHERE c.id=p_check;
 IF identifier IS NULL THEN RETURN NULL; END IF;
 PERFORM network_control._active_identifier(identifier);
 SELECT cv.* INTO v FROM monitoring.checks c JOIN monitoring.check_versions cv
   ON (cv.check_id,cv.revision)=(c.id,c.current_revision) WHERE c.id=p_check AND c.enabled;
 IF NOT FOUND OR v.identifier_id<>identifier THEN RETURN NULL; END IF;
 IF NOT (COALESCE((v.namespace,v.target_ipv4,v.port)=(p_legacy_namespace,p_legacy_ip,p_legacy_port),false)
     OR network_control.monitoring_target(v.resource_id,v.identifier_id,v.namespace,v.target_ipv4,v.port))
 THEN RETURN NULL; END IF;
 RETURN monitoring.pilot_claim(p_run,p_operation,p_instance,p_check,v.namespace,v.target_ipv4,v.port);
END
$$;
