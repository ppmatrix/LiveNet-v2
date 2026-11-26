-- MON-DISP-01 storage protocol only. No sockets, autonomous COMMITs or jobs.
CREATE FUNCTION network_control._audit(p_action text,p_actor uuid,p_entity uuid,p_changes jsonb)
RETURNS uuid LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE e uuid:=gen_random_uuid();
BEGIN
 INSERT INTO audit.events(id,occurred_at,actor_type,actor_id,action,entity_type,entity_id,outcome,changes,context)
 VALUES(e,clock_timestamp(),CASE WHEN p_actor IS NULL THEN 'system' ELSE 'user' END,p_actor,p_action,CASE WHEN p_action LIKE 'inventory.identifier.%' THEN 'inventory.resource_identifier' ELSE 'monitoring' END,p_entity,'success',p_changes,'{}');
 RETURN e;
END $$;

CREATE FUNCTION network_control._authorize(p_actor uuid,p_role text)
RETURNS void LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
BEGIN
 IF NOT EXISTS(SELECT FROM security.local_users u WHERE u.id=p_actor AND u.status='active')
 OR NOT EXISTS(SELECT FROM security.global_role_grants g WHERE g.user_id=p_actor AND g.role=p_role AND g.scope_type='global' AND g.scope_id IS NULL)
 OR NOT EXISTS(SELECT FROM security.global_role_grants g WHERE g.user_id=p_actor AND g.role='inventory_editor' AND g.scope_type='global' AND g.scope_id IS NULL)
 THEN RAISE EXCEPTION 'MON_FORBIDDEN' USING ERRCODE='42501'; END IF;
END $$;

CREATE FUNCTION network_control._domain(p_domain text)
RETURNS void LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE c network_control.control%ROWTYPE;
BEGIN
 SELECT * INTO STRICT c FROM network_control.control WHERE id=1;
 IF (p_domain='monitoring' AND session_user=c.worker_role) OR (p_domain='discovery' AND session_user=c.runtime_role) THEN RETURN; END IF;
 RAISE EXCEPTION 'NETWORK_DOMAIN_FORBIDDEN' USING ERRCODE='42501';
END $$;

CREATE FUNCTION network_control._barrier(p_id uuid)
RETURNS void LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
BEGIN
 PERFORM pg_advisory_xact_lock(hashtextextended('MON/identifier/'||p_id::text,0));
 INSERT INTO network_control.identifier_barriers(identifier_id,status,closed_at)
 SELECT id,CASE WHEN valid_until IS NULL THEN 'open' ELSE 'closed' END,valid_until FROM inventory.resource_identifiers WHERE id=p_id
 ON CONFLICT DO NOTHING;
 -- Closed metadata uses the persisted validity timestamp, never a guessed time.
 PERFORM 1 FROM network_control.identifier_barriers WHERE identifier_id=p_id FOR UPDATE;
 IF NOT FOUND THEN RAISE EXCEPTION 'MON_IDENTIFIER_NOT_FOUND'; END IF;
END $$;

CREATE FUNCTION network_control._lock_identifier(p_id uuid)
RETURNS inventory.resource_identifiers LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE i inventory.resource_identifiers%ROWTYPE; k bigint;
BEGIN
 PERFORM network_control._barrier(p_id);
 SELECT * INTO STRICT i FROM inventory.resource_identifiers WHERE id=p_id;
 IF i.namespace IS NULL OR i.namespace COLLATE "C" !~ '^[a-z0-9][a-z0-9._:-]{0,254}$' OR i.identifier_type NOT IN ('ipv4','IPv4') THEN RAISE EXCEPTION 'MON_INVALID_IDENTIFIER'; END IF;
 k:=('x'||substr(encode(sha256(convert_to('["LiveNet/INV-ID-01","'||i.namespace||'","'||i.normalized_value||'"]','UTF8')),'hex'),1,16))::bit(64)::bigint;
 PERFORM pg_advisory_xact_lock(k);
 PERFORM 1 FROM inventory.resources WHERE id=i.resource_id FOR UPDATE;
 SELECT * INTO STRICT i FROM inventory.resource_identifiers WHERE id=p_id FOR UPDATE;
 RETURN i;
END $$;

CREATE FUNCTION network_control._active_identifier(p_id uuid)
RETURNS inventory.resource_identifiers LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE i inventory.resource_identifiers%ROWTYPE;
BEGIN
 i:=network_control._lock_identifier(p_id);
 IF i.valid_until IS NOT NULL OR i.valid_from>clock_timestamp() OR EXISTS(SELECT FROM network_control.identifier_barriers WHERE identifier_id=p_id AND status<>'open') THEN RAISE EXCEPTION 'MON_IDENTIFIER_CLOSING'; END IF;
 IF family(i.normalized_value::inet)<>4 OR masklen(i.normalized_value::inet)<>32 OR host(i.normalized_value::inet)<>i.normalized_value THEN RAISE EXCEPTION 'MON_INVALID_IPV4'; END IF;
 RETURN i;
END $$;

CREATE FUNCTION network_control._leader(p_instance uuid,p_require_live boolean DEFAULT true)
RETURNS network_control.instances LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE i network_control.instances%ROWTYPE; k bigint; lease bigint;
BEGIN
 SELECT * INTO STRICT i FROM network_control.instances WHERE id=p_instance;
 PERFORM network_control._domain(i.domain);
 k:=CASE WHEN i.domain='discovery' THEN 701030113 ELSE 701030114 END;
 lease:=hashtextextended('MON/instance/'||i.id::text,0);
 IF p_require_live AND (i.status<>'ready' OR NOT EXISTS(SELECT FROM pg_locks l JOIN pg_stat_activity a USING(pid)
 WHERE l.locktype='advisory' AND l.granted AND l.classid::bigint=0 AND l.objid::bigint=k AND l.objsubid=1
 AND l.pid=i.backend_pid AND a.datname=current_database()) OR NOT EXISTS(SELECT FROM pg_locks l WHERE l.pid=i.backend_pid AND l.locktype='advisory' AND l.granted AND l.objsubid=1 AND l.classid::bigint=((lease>>32)&4294967295) AND l.objid::bigint=(lease&4294967295)))
 THEN RAISE EXCEPTION 'NETWORK_LEADERSHIP_LOST'; END IF;
 RETURN i;
END $$;

CREATE FUNCTION network_control._allowed(p_namespace text,p_ip inet,p_port integer)
RETURNS boolean LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog AS $$
 SELECT NOT c.paused AND family(p_ip)=4 AND masklen(p_ip)=32 AND
 (p_ip <<= '10.0.0.0/8'::inet OR p_ip <<= '172.16.0.0/12'::inet OR p_ip <<= '192.168.0.0/16'::inet) AND
 COALESCE(c.policy->p_namespace->'ports' @> jsonb_build_array(p_port),false) AND
 EXISTS(SELECT FROM jsonb_array_elements_text(c.policy->p_namespace->'networks') n(cidr)
 WHERE p_ip <<= n.cidr::inet AND (masklen(n.cidr::inet)>=31 OR (p_ip<>network(n.cidr::inet)::inet AND p_ip<>broadcast(n.cidr::inet))))
 FROM network_control.control c WHERE c.id=1
$$;

CREATE FUNCTION network_control._register_instance(p_id uuid,p_domain text,p_host uuid,p_boot uuid,p_pid integer,p_ticks bigint,p_started timestamptz)
RETURNS bigint LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE e bigint; k bigint; b timestamptz;
BEGIN
 PERFORM network_control._domain(p_domain);
 k:=CASE WHEN p_domain='discovery' THEN 701030113 ELSE 701030114 END;
 IF NOT EXISTS(SELECT FROM pg_locks WHERE locktype='advisory' AND granted AND pid=pg_backend_pid() AND classid::bigint=0 AND objid::bigint=k AND objsubid=1)
 THEN RAISE EXCEPTION 'NETWORK_LEADER_LOCK_REQUIRED'; END IF;
 PERFORM pg_advisory_xact_lock(701030115);
 IF EXISTS(SELECT FROM network_control.instances WHERE domain=p_domain AND status<>'closed') THEN RAISE EXCEPTION 'NETWORK_PREVIOUS_OWNER_UNRESOLVED'; END IF;
 SELECT COALESCE(max(epoch),0)+1 INTO e FROM network_control.instances;
 IF p_started IS NULL THEN RAISE EXCEPTION 'NETWORK_BACKEND_IDENTITY_REQUIRED';END IF;
 b:=p_started;PERFORM pg_advisory_lock(hashtextextended('MON/instance/'||p_id::text,0));
 INSERT INTO network_control.instances VALUES(p_id,p_domain,p_host,p_boot,p_pid,p_ticks,pg_backend_pid(),b,e,'ready',clock_timestamp());
 RETURN e;
END $$;

CREATE FUNCTION network_control.register_instance(p_id uuid,p_domain text,p_host uuid,p_boot uuid,p_pid integer,p_ticks bigint)
RETURNS bigint LANGUAGE sql SECURITY INVOKER SET search_path=pg_catalog AS $$
 SELECT network_control._register_instance(p_id,p_domain,p_host,p_boot,p_pid,p_ticks,
 (SELECT backend_start FROM pg_stat_activity WHERE pid=pg_backend_pid()))
$$;

CREATE FUNCTION monitoring._receipt(p_actor uuid,p_key uuid,p_action text,p_resource uuid,p_check uuid,p_payload jsonb)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE r monitoring.command_receipts%ROWTYPE; h text;
BEGIN
 PERFORM pg_advisory_xact_lock(hashtextextended('MON/command/'||p_actor::text||'/'||p_key::text,0));
 h:=encode(sha256(convert_to(jsonb_build_array(p_action,p_resource,p_payload)::text,'UTF8')),'hex');
 SELECT * INTO r FROM monitoring.command_receipts WHERE actor_id=p_actor AND request_id=p_key;
 IF FOUND THEN
  IF r.request_hash<>h OR r.action<>p_action OR (p_check IS NOT NULL AND r.check_id<>p_check) THEN RAISE EXCEPTION 'MON_IDEMPOTENCY_CONFLICT'; END IF;
  RETURN r.response;
 END IF;
 RETURN NULL;
END $$;

CREATE FUNCTION monitoring._record(p_actor uuid,p_key uuid,p_action text,p_resource uuid,p_check uuid,p_payload jsonb,p_response jsonb,p_mutated boolean DEFAULT true)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE e uuid;
BEGIN
 IF p_mutated THEN e:=network_control._audit('monitoring.check.'||p_action,p_actor,p_check,p_response);
 ELSE SELECT event_id INTO STRICT e FROM monitoring.command_receipts WHERE check_id=p_check ORDER BY created_at DESC,request_id LIMIT 1;END IF;
 INSERT INTO monitoring.command_receipts VALUES(p_actor,p_key,p_check,encode(sha256(convert_to(jsonb_build_array(p_action,p_resource,p_payload)::text,'UTF8')),'hex'),p_action,p_response,e,clock_timestamp());
 RETURN p_response;
END $$;

CREATE FUNCTION monitoring._validate_config(p_config jsonb) RETURNS void LANGUAGE plpgsql SECURITY INVOKER SET search_path=pg_catalog AS $$
BEGIN
 IF jsonb_typeof(p_config)<>'object' OR EXISTS(SELECT FROM jsonb_object_keys(p_config) k WHERE k NOT IN ('identifier_id','namespace','port','interval_seconds','timeout_ms'))
 OR jsonb_typeof(p_config->'identifier_id')<>'string' OR jsonb_typeof(p_config->'namespace')<>'string'
 OR NOT p_config ?& ARRAY['identifier_id','namespace','port'] OR jsonb_typeof(p_config->'port')<>'number'
 OR (p_config ? 'interval_seconds' AND jsonb_typeof(p_config->'interval_seconds')<>'number')
 OR (p_config ? 'timeout_ms' AND jsonb_typeof(p_config->'timeout_ms')<>'number') THEN RAISE EXCEPTION 'MON_INVALID_CONFIGURATION'; END IF;
END $$;

CREATE FUNCTION monitoring._version(p_check uuid,p_revision bigint,p_resource uuid,p_actor uuid,p_config jsonb)
RETURNS void LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE i inventory.resource_identifiers%ROWTYPE;
BEGIN
 PERFORM monitoring._validate_config(p_config);
 i:=network_control._active_identifier((p_config->>'identifier_id')::uuid);
 IF i.resource_id<>p_resource OR i.namespace<>p_config->>'namespace' OR EXISTS(SELECT FROM inventory.resources WHERE id=p_resource AND (administrative_state='archived' OR archived_at IS NOT NULL)) THEN RAISE EXCEPTION 'MON_INVALID_TARGET'; END IF;
 INSERT INTO monitoring.check_versions VALUES(p_check,p_revision,p_resource,i.id,i.namespace,i.normalized_value::inet,
 (p_config->>'port')::integer,COALESCE((p_config->>'interval_seconds')::integer,60),COALESCE((p_config->>'timeout_ms')::integer,3000),p_actor,clock_timestamp());
END $$;

CREATE FUNCTION monitoring.create_check(p_check uuid,p_resource uuid,p_actor uuid,p_key uuid,p_config jsonb)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE old jsonb; i inventory.resource_identifiers%ROWTYPE;
BEGIN
 PERFORM network_control._authorize(p_actor,'monitoring_editor');
 old:=monitoring._receipt(p_actor,p_key,'created',p_resource,NULL,p_config); IF old IS NOT NULL THEN RETURN old; END IF;
 i:=network_control._active_identifier((p_config->>'identifier_id')::uuid);
 IF i.resource_id<>p_resource THEN RAISE EXCEPTION 'MON_INVALID_TARGET'; END IF;
 INSERT INTO monitoring.checks VALUES(p_check,p_resource,1,1,false,1,p_actor,clock_timestamp(),clock_timestamp(),NULL);
 PERFORM monitoring._version(p_check,1,p_resource,p_actor,p_config);
 INSERT INTO monitoring.schedule VALUES(p_check,1,NULL,NULL,1,NULL);
 INSERT INTO monitoring.states VALUES(p_check,1,1,'unknown',0,0,0,NULL,NULL,clock_timestamp());
 RETURN monitoring._record(p_actor,p_key,'created',p_resource,p_check,p_config,jsonb_build_object('id',p_check,'row_version',1,'revision',1,'enabled',false));
END $$;

CREATE FUNCTION monitoring.edit_check(p_check uuid,p_actor uuid,p_key uuid,p_expected bigint,p_config jsonb)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE c monitoring.checks%ROWTYPE; v monitoring.check_versions%ROWTYPE; old jsonb; payload jsonb; i inventory.resource_identifiers%ROWTYPE; s bigint;
BEGIN
 PERFORM network_control._authorize(p_actor,'monitoring_editor');
 SELECT * INTO STRICT c FROM monitoring.checks WHERE id=p_check;
 payload:=jsonb_build_object('expected',p_expected,'config',p_config,'check',p_check);
 old:=monitoring._receipt(p_actor,p_key,'configured',c.resource_id,p_check,payload);IF old IS NOT NULL THEN RETURN old; END IF;
 i:=network_control._active_identifier((p_config->>'identifier_id')::uuid);
 SELECT * INTO STRICT c FROM monitoring.checks WHERE id=p_check FOR UPDATE;
 IF c.row_version<>p_expected THEN RAISE EXCEPTION 'MON_VERSION_CONFLICT'; END IF;
 IF c.enabled THEN RAISE EXCEPTION 'MON_CHECK_MUST_BE_DISABLED'; END IF;
 PERFORM monitoring._validate_config(p_config);
 IF EXISTS(SELECT FROM inventory.resources WHERE id=c.resource_id AND (administrative_state='archived' OR archived_at IS NOT NULL)) THEN RAISE EXCEPTION 'MON_RESOURCE_ARCHIVED';END IF;
 SELECT * INTO STRICT v FROM monitoring.check_versions WHERE check_id=p_check AND revision=c.current_revision;
 IF v.identifier_id=(p_config->>'identifier_id')::uuid AND v.namespace=p_config->>'namespace' AND v.port=(p_config->>'port')::integer AND v.interval_seconds=COALESCE((p_config->>'interval_seconds')::integer,60) AND v.timeout_ms=COALESCE((p_config->>'timeout_ms')::integer,3000) THEN
  RETURN monitoring._record(p_actor,p_key,'configured',c.resource_id,p_check,payload,jsonb_build_object('id',p_check,'row_version',c.row_version,'revision',c.current_revision,'enabled',false),false);
 END IF;
 PERFORM monitoring._version(p_check,c.current_revision+1,c.resource_id,p_actor,p_config);
 UPDATE monitoring.checks SET current_revision=current_revision+1,row_version=row_version+1,authorization_generation=authorization_generation+1,updated_at=clock_timestamp(),blocked_reason=NULL WHERE id=p_check RETURNING * INTO c;
 SELECT next_sequence-1 INTO s FROM monitoring.schedule WHERE check_id=p_check FOR UPDATE;
 UPDATE monitoring.schedule SET generation=c.authorization_generation,next_due_at=NULL WHERE check_id=p_check;
 INSERT INTO monitoring.states VALUES(p_check,c.current_revision,c.authorization_generation,'unknown',0,0,s,NULL,NULL,clock_timestamp());
 RETURN monitoring._record(p_actor,p_key,'configured',c.resource_id,p_check,payload,jsonb_build_object('id',p_check,'row_version',c.row_version,'revision',c.current_revision,'enabled',false));
END $$;

CREATE FUNCTION monitoring.set_enabled(p_check uuid,p_actor uuid,p_key uuid,p_expected bigint,p_enabled boolean)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE c monitoring.checks%ROWTYPE; v monitoring.check_versions%ROWTYPE; old jsonb; payload jsonb; action text; s bigint;
BEGIN
 PERFORM network_control._authorize(p_actor,'monitoring_operator');
 SELECT * INTO STRICT c FROM monitoring.checks WHERE id=p_check;
 SELECT * INTO STRICT v FROM monitoring.check_versions WHERE check_id=p_check AND revision=c.current_revision;
 action:=CASE WHEN p_enabled THEN 'enabled' ELSE 'disabled' END;
 payload:=jsonb_build_object('expected',p_expected,'enabled',p_enabled,'check',p_check);
 old:=monitoring._receipt(p_actor,p_key,action,c.resource_id,p_check,payload);IF old IS NOT NULL THEN RETURN old; END IF;
 IF p_enabled THEN PERFORM network_control._active_identifier(v.identifier_id); ELSE PERFORM network_control._lock_identifier(v.identifier_id); END IF;
 SELECT * INTO STRICT c FROM monitoring.checks WHERE id=p_check FOR UPDATE;
 IF c.row_version<>p_expected THEN RAISE EXCEPTION 'MON_VERSION_CONFLICT'; END IF;
 IF p_enabled AND (EXISTS(SELECT FROM inventory.resources WHERE id=c.resource_id AND administrative_state<>'active') OR NOT COALESCE(network_control._allowed(v.namespace,v.target_ipv4,v.port),false)) THEN RAISE EXCEPTION 'MON_TARGET_NOT_ALLOWED'; END IF;
 IF c.enabled=p_enabled THEN RETURN monitoring._record(p_actor,p_key,action,c.resource_id,p_check,payload,jsonb_build_object('id',p_check,'row_version',c.row_version,'revision',c.current_revision,'enabled',c.enabled),false);END IF;
 UPDATE monitoring.checks SET enabled=p_enabled,row_version=row_version+1,authorization_generation=authorization_generation+1,updated_at=clock_timestamp(),blocked_reason=NULL WHERE id=p_check RETURNING * INTO c;
 SELECT next_sequence-1 INTO s FROM monitoring.schedule WHERE check_id=p_check FOR UPDATE;
 UPDATE monitoring.schedule SET generation=c.authorization_generation,anchor_at=CASE WHEN p_enabled THEN clock_timestamp() ELSE anchor_at END,next_due_at=CASE WHEN p_enabled THEN clock_timestamp()+make_interval(secs=>v.interval_seconds) ELSE NULL END WHERE check_id=p_check;
 UPDATE monitoring.states SET generation=c.authorization_generation,failure_count=0,success_count=0,last_processed_sequence=greatest(last_processed_sequence,s),updated_at=clock_timestamp() WHERE check_id=p_check AND revision=c.current_revision;
 RETURN monitoring._record(p_actor,p_key,action,c.resource_id,p_check,payload,jsonb_build_object('id',p_check,'row_version',c.row_version,'revision',c.current_revision,'enabled',c.enabled));
END $$;

CREATE FUNCTION network_control.reserve_operation(p_id uuid,p_instance uuid,p_namespace text,p_ip inet,p_port integer,p_job uuid DEFAULT NULL,p_run uuid DEFAULT NULL,p_identifier uuid DEFAULT NULL)
RETURNS integer LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE i network_control.instances%ROWTYPE; r monitoring.runs%ROWTYPE; c monitoring.checks%ROWTYPE; v monitoring.check_versions%ROWTYPE; slot integer;
BEGIN
 i:=network_control._leader(p_instance);
 IF NOT COALESCE(network_control._allowed(p_namespace,p_ip,p_port),false) THEN RAISE EXCEPTION 'NETWORK_NOT_ALLOWED_OR_PAUSED'; END IF;
 IF i.domain='monitoring' THEN
  SELECT * INTO STRICT r FROM monitoring.runs WHERE id=p_run;
  PERFORM network_control._active_identifier(p_identifier);
  SELECT * INTO STRICT c FROM monitoring.checks WHERE id=r.check_id FOR UPDATE;
  SELECT * INTO STRICT v FROM monitoring.check_versions WHERE check_id=c.id AND revision=c.current_revision;
  IF p_job IS NOT NULL OR r.instance_id<>i.id OR r.epoch<>i.epoch OR r.status<>'admitted' OR NOT c.enabled OR c.current_revision<>r.revision OR c.authorization_generation<>r.generation OR v.identifier_id<>p_identifier OR v.namespace<>p_namespace OR v.target_ipv4<>p_ip OR v.port<>p_port THEN RAISE EXCEPTION 'NETWORK_INVALID_RUN'; END IF;
 ELSE
  IF p_run IS NOT NULL OR p_identifier IS NOT NULL OR NOT EXISTS(SELECT FROM discovery.jobs WHERE id=p_job AND status='running' AND policy->>'network_namespace'=p_namespace) THEN RAISE EXCEPTION 'NETWORK_INVALID_DISCOVERY_JOB'; END IF;
 END IF;
 PERFORM pg_advisory_xact_lock(701030115);
 PERFORM network_control._leader(p_instance);
 IF EXISTS(SELECT FROM network_control.operations WHERE namespace=p_namespace AND target_ipv4=p_ip AND port=p_port AND status IN ('reserved','in_flight','uncertain')) THEN RETURN NULL; END IF;
 SELECT n INTO slot FROM generate_series(1,10) n WHERE NOT EXISTS(SELECT FROM network_control.operations o WHERE o.slot_no=n AND o.status IN ('reserved','in_flight','uncertain')) ORDER BY n LIMIT 1;
 IF slot IS NULL THEN RETURN NULL; END IF;
 INSERT INTO network_control.operations VALUES(p_id,i.domain,i.id,i.epoch,p_run,p_job,p_identifier,p_namespace,p_ip,p_port,slot,'reserved',clock_timestamp(),NULL,NULL,NULL);
 RETURN slot;
END $$;

CREATE FUNCTION monitoring._gap(p_check uuid,p_revision bigint,p_generation bigint,p_seq bigint)
RETURNS void LANGUAGE sql SECURITY DEFINER SET search_path=pg_catalog AS $$
 UPDATE monitoring.states s SET last_processed_sequence=p_seq,failure_count=0,success_count=0,updated_at=clock_timestamp()
 FROM monitoring.checks c WHERE s.check_id=p_check AND s.revision=p_revision AND c.id=s.check_id AND c.current_revision=s.revision
 AND c.authorization_generation=p_generation AND s.generation=p_generation AND s.last_processed_sequence<p_seq
$$;

CREATE FUNCTION monitoring.claim_occurrence(p_run uuid,p_operation uuid,p_instance uuid,p_check uuid)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE i network_control.instances%ROWTYPE;c monitoring.checks%ROWTYPE;v monitoring.check_versions%ROWTYPE;s monitoring.schedule%ROWTYPE;t timestamptz:=clock_timestamp();slot_at timestamptz;n bigint;slot integer;skip text;
BEGIN
 i:=network_control._leader(p_instance);IF i.domain<>'monitoring' THEN RAISE EXCEPTION 'MON_WORKER_REQUIRED'; END IF;
 SELECT * INTO STRICT c FROM monitoring.checks WHERE id=p_check;
 SELECT * INTO STRICT v FROM monitoring.check_versions WHERE check_id=p_check AND revision=c.current_revision;
 PERFORM network_control._active_identifier(v.identifier_id);
 SELECT * INTO STRICT c FROM monitoring.checks WHERE id=p_check FOR UPDATE;
 SELECT * INTO STRICT s FROM monitoring.schedule WHERE check_id=p_check FOR UPDATE;
 IF NOT c.enabled OR c.blocked_reason IS NOT NULL OR c.current_revision<>v.revision OR c.authorization_generation<>s.generation THEN RAISE EXCEPTION 'MON_NOT_ENABLED'; END IF;
 IF EXISTS(SELECT FROM inventory.resources WHERE id=c.resource_id AND administrative_state<>'active') THEN RAISE EXCEPTION 'MON_RESOURCE_NOT_ACTIVE'; END IF;
 IF s.next_due_at IS NULL OR s.next_due_at>t THEN RETURN NULL; END IF;
 IF t<s.anchor_at OR (s.last_slot IS NOT NULL AND t<s.last_slot) THEN RAISE EXCEPTION 'MON_CLOCK_UNCERTAIN'; END IF;
 slot_at:=s.anchor_at+floor(extract(epoch FROM (t-s.anchor_at))/v.interval_seconds)::double precision*make_interval(secs=>v.interval_seconds);
 n:=s.next_sequence;
 UPDATE monitoring.schedule SET next_sequence=n+1,last_slot=slot_at,next_due_at=slot_at+make_interval(secs=>v.interval_seconds) WHERE check_id=p_check;
 IF EXISTS(SELECT FROM monitoring.runs WHERE check_id=p_check AND status IN ('admitted','running','uncertain')) THEN skip:='skipped_overlap'; END IF;
 INSERT INTO monitoring.runs VALUES(p_run,p_check,v.revision,s.generation,n,slot_at,i.id,i.epoch,COALESCE(skip,'admitted'),t,NULL,CASE WHEN skip IS NOT NULL THEN t ELSE NULL END);
 IF skip IS NULL THEN
  slot:=network_control.reserve_operation(p_operation,i.id,v.namespace,v.target_ipv4,v.port,NULL,p_run,v.identifier_id);
  IF slot IS NULL THEN skip:='skipped_capacity';UPDATE monitoring.runs SET status=skip,finished_at=t WHERE id=p_run;END IF;
 END IF;
 IF skip IS NOT NULL THEN PERFORM monitoring._gap(p_check,v.revision,s.generation,n);END IF;
 RETURN jsonb_build_object('run_id',p_run,'sequence',n,'status',COALESCE(skip,'admitted'),'operation_id',CASE WHEN slot IS NOT NULL THEN p_operation ELSE NULL END);
END $$;

CREATE FUNCTION network_control.start_operation(p_id uuid,p_instance uuid)
RETURNS void LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE i network_control.instances%ROWTYPE;o network_control.operations%ROWTYPE;r monitoring.runs%ROWTYPE;c monitoring.checks%ROWTYPE;
BEGIN
 i:=network_control._leader(p_instance);SELECT * INTO STRICT o FROM network_control.operations WHERE id=p_id;
 IF o.instance_id<>i.id OR o.epoch<>i.epoch THEN RAISE EXCEPTION 'NETWORK_OWNER_MISMATCH';END IF;
 IF o.domain='monitoring' THEN
  PERFORM network_control._active_identifier(o.identifier_id);
  SELECT * INTO STRICT r FROM monitoring.runs WHERE id=o.run_id;
  SELECT * INTO STRICT c FROM monitoring.checks WHERE id=r.check_id FOR UPDATE;
  IF NOT c.enabled OR c.current_revision<>r.revision OR c.authorization_generation<>r.generation OR c.blocked_reason IS NOT NULL OR EXISTS(SELECT FROM inventory.resources WHERE id=c.resource_id AND administrative_state<>'active') THEN RAISE EXCEPTION 'MON_STALE_GENERATION';END IF;
 ELSE
  IF NOT EXISTS(SELECT FROM discovery.jobs WHERE id=o.job_id AND status='running') THEN RAISE EXCEPTION 'NETWORK_JOB_NOT_RUNNING'; END IF;
 END IF;
 IF NOT COALESCE(network_control._allowed(o.namespace,o.target_ipv4,o.port),false) THEN RAISE EXCEPTION 'NETWORK_NOT_ALLOWED_OR_PAUSED';END IF;
 PERFORM pg_advisory_xact_lock(701030115);
 PERFORM network_control._leader(p_instance);
 UPDATE network_control.operations SET status='in_flight',started_at=clock_timestamp() WHERE id=p_id AND status='reserved';
 IF NOT FOUND THEN RAISE EXCEPTION 'NETWORK_PERMISSION_ALREADY_CONSUMED';END IF;
 IF o.run_id IS NOT NULL THEN UPDATE monitoring.runs SET status='running',started_at=clock_timestamp() WHERE id=o.run_id;END IF;
END $$;

CREATE FUNCTION network_control.mark_uncertain(p_id uuid,p_instance uuid)
RETURNS void LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE i network_control.instances%ROWTYPE;
BEGIN
 i:=network_control._leader(p_instance,false);
 UPDATE network_control.operations SET status='uncertain' WHERE id=p_id AND instance_id=i.id AND status IN ('reserved','in_flight','uncertain');
 IF NOT FOUND THEN RAISE EXCEPTION 'NETWORK_NOT_ACTIVE_OWNER';END IF;
 UPDATE monitoring.runs SET status='uncertain' WHERE id=(SELECT run_id FROM network_control.operations WHERE id=p_id);
 PERFORM network_control._audit('network.operation.uncertain',NULL,p_id,'{}');
END $$;

CREATE FUNCTION network_control.close_operation(p_id uuid,p_instance uuid,p_proof text)
RETURNS void LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE i network_control.instances%ROWTYPE;o network_control.operations%ROWTYPE;r monitoring.runs%ROWTYPE;
BEGIN
 i:=network_control._leader(p_instance,false);
 IF p_proof NOT IN ('no_socket_created','socket_closed') THEN RAISE EXCEPTION 'NETWORK_CLOSURE_PROOF_REQUIRED';END IF;
 SELECT * INTO STRICT o FROM network_control.operations WHERE id=p_id;
 IF o.instance_id<>i.id THEN RAISE EXCEPTION 'NETWORK_OWNER_MISMATCH';END IF;
 IF o.identifier_id IS NOT NULL THEN PERFORM network_control._lock_identifier(o.identifier_id);END IF;
 IF o.run_id IS NOT NULL THEN
  SELECT * INTO STRICT r FROM monitoring.runs WHERE id=o.run_id;
  PERFORM 1 FROM monitoring.checks WHERE id=r.check_id FOR UPDATE;
  PERFORM 1 FROM monitoring.runs WHERE id=r.id FOR UPDATE;
 END IF;
 PERFORM pg_advisory_xact_lock(701030115);
 SELECT * INTO STRICT o FROM network_control.operations WHERE id=p_id FOR UPDATE;
 IF o.status IN ('closed','interrupted') THEN RETURN;END IF;
 UPDATE network_control.operations SET status='interrupted',closed_at=clock_timestamp(),closure_proof=p_proof WHERE id=p_id;
 IF o.run_id IS NOT NULL THEN
  UPDATE monitoring.runs SET status='interrupted',finished_at=clock_timestamp() WHERE id=o.run_id;
  PERFORM monitoring._gap(r.check_id,r.revision,r.generation,r.sequence);
 END IF;
END $$;

CREATE FUNCTION monitoring.complete_run(p_run uuid,p_operation uuid,p_instance uuid,p_result uuid,p_code text,p_completed timestamptz,p_duration integer)
RETURNS text LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE i network_control.instances%ROWTYPE;o network_control.operations%ROWTYPE;r monitoring.runs%ROWTYPE;c monitoring.checks%ROWTYPE;s monitoring.states%ROWTYPE;old monitoring.results%ROWTYPE;
 eligible boolean;success boolean;reason text;f integer;u integer;new_state text;live boolean;
BEGIN
 i:=network_control._leader(p_instance,false);
 IF i.domain<>'monitoring' THEN RAISE EXCEPTION 'MON_WORKER_REQUIRED';END IF;
 SELECT * INTO STRICT o FROM network_control.operations WHERE id=p_operation;
 IF o.run_id<>p_run OR o.instance_id<>i.id OR o.started_at IS NULL THEN RAISE EXCEPTION 'MON_INVALID_RESULT_OWNER';END IF;
 PERFORM network_control._lock_identifier(o.identifier_id);
 SELECT * INTO STRICT r FROM monitoring.runs WHERE id=p_run;
 SELECT * INTO STRICT c FROM monitoring.checks WHERE id=r.check_id FOR UPDATE;
 PERFORM 1 FROM monitoring.runs WHERE id=r.id FOR UPDATE;
 SELECT * INTO old FROM monitoring.results WHERE run_id=p_run;
 IF FOUND THEN
  IF old.id<>p_result OR old.operation_id<>p_operation OR old.technical_code<>p_code OR old.completed_at<>p_completed OR old.duration_ms<>p_duration THEN RAISE EXCEPTION 'MON_RESULT_CONTRADICTION';END IF;
  RETURN old.application_reason;
 END IF;
 IF p_code NOT IN ('connected','refused','timeout','network_error','local_error','unclassified_error') OR p_duration<0 THEN RAISE EXCEPTION 'MON_INVALID_RESULT';END IF;
 SELECT * INTO STRICT s FROM monitoring.states WHERE check_id=r.check_id AND revision=r.revision FOR UPDATE;
 eligible:=p_code IN ('connected','refused','timeout','network_error');success:=p_code='connected';reason:='applied';
 BEGIN PERFORM network_control._leader(p_instance);live:=true;EXCEPTION WHEN raise_exception THEN live:=false;END;
 IF c.current_revision<>r.revision THEN reason:='superseded_configuration';
 ELSIF NOT c.enabled OR c.authorization_generation<>r.generation OR s.generation<>r.generation THEN reason:='superseded_generation';
 ELSIF NOT live THEN reason:='stale_leadership';
 ELSIF r.status NOT IN ('running','uncertain') THEN reason:='run_interrupted';
 ELSIF EXISTS(SELECT FROM inventory.resource_identifiers WHERE id=o.identifier_id AND valid_until IS NOT NULL) OR EXISTS(SELECT FROM network_control.identifier_barriers WHERE identifier_id=o.identifier_id AND status<>'open') THEN reason:='identifier_closed';
 ELSIF r.sequence<=s.last_processed_sequence THEN reason:='late_sequence';
 ELSIF p_completed>clock_timestamp() OR p_completed<o.started_at OR (s.last_eligible_completed_at IS NOT NULL AND p_completed<s.last_eligible_completed_at) THEN reason:='clock_uncertain';
 ELSIF r.sequence>s.last_processed_sequence+1 THEN reason:='sequence_gap';END IF;
 INSERT INTO monitoring.results VALUES(p_result,p_run,p_operation,r.check_id,r.revision,r.sequence,p_code,eligible,success,p_completed,p_duration,reason);
 IF reason IN ('applied','sequence_gap','clock_uncertain') THEN
  f:=CASE WHEN reason IN ('sequence_gap','clock_uncertain') THEN 0 ELSE s.failure_count END;
  u:=CASE WHEN reason IN ('sequence_gap','clock_uncertain') THEN 0 ELSE s.success_count END;
  IF NOT eligible OR reason='clock_uncertain' THEN f:=0;u:=0;
  ELSIF success THEN u:=least(u+1,2);f:=0;ELSE f:=least(f+1,3);u:=0;END IF;
  new_state:=CASE WHEN u=2 THEN 'up' WHEN f=3 THEN 'down' ELSE s.confirmed_state END;
  UPDATE monitoring.states SET confirmed_state=new_state,failure_count=f,success_count=u,last_processed_sequence=r.sequence,last_result_id=p_result,
   last_eligible_completed_at=CASE WHEN eligible AND reason<>'clock_uncertain' THEN p_completed ELSE last_eligible_completed_at END,updated_at=clock_timestamp()
   WHERE check_id=r.check_id AND revision=r.revision;
  IF new_state<>s.confirmed_state THEN INSERT INTO monitoring.transitions VALUES(gen_random_uuid(),r.check_id,r.revision,p_result,s.confirmed_state,new_state,p_completed,reason);END IF;
 END IF;
 PERFORM pg_advisory_xact_lock(701030115);
 UPDATE network_control.operations SET status='closed',closed_at=clock_timestamp(),closure_proof='socket_closed' WHERE id=p_operation AND status IN ('in_flight','uncertain');
 UPDATE monitoring.runs SET status='completed',finished_at=clock_timestamp() WHERE id=p_run AND status IN ('running','uncertain');
 RETURN reason;
END $$;

CREATE FUNCTION network_control.begin_identifier_close(p_id uuid,p_actor uuid,p_expected integer,p_intent uuid)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE i inventory.resource_identifiers%ROWTYPE;r inventory.resources%ROWTYPE;b network_control.identifier_barriers%ROWTYPE;
BEGIN
 PERFORM network_control._authorize(p_actor,'inventory_editor');i:=network_control._lock_identifier(p_id);
 SELECT * INTO STRICT r FROM inventory.resources WHERE id=i.resource_id;
 IF i.source_type<>'manual' THEN RAISE EXCEPTION 'MON_IDENTIFIER_READ_ONLY';END IF;
 IF p_expected>r.row_version OR (i.valid_until IS NULL AND p_expected<>r.row_version) THEN RAISE EXCEPTION 'MON_VERSION_CONFLICT';END IF;
 IF i.valid_until IS NOT NULL THEN RETURN jsonb_build_object('state','closed','row_version',r.row_version);END IF;
 IF r.administrative_state='archived' OR r.archived_at IS NOT NULL THEN RAISE EXCEPTION 'MON_RESOURCE_ARCHIVED';END IF;
 SELECT * INTO STRICT b FROM network_control.identifier_barriers WHERE identifier_id=p_id;
 IF b.status='open' THEN
  UPDATE network_control.identifier_barriers SET status='closing',generation=generation+1,intent_id=p_intent,actor_id=p_actor,closing_at=clock_timestamp() WHERE identifier_id=p_id RETURNING * INTO b;
  PERFORM network_control._audit('inventory.identifier.close_pending',p_actor,p_id,jsonb_build_object('intent',p_intent));
 END IF;
 RETURN jsonb_build_object('state',b.status,'intent',b.intent_id,'row_version',r.row_version);
END $$;

CREATE FUNCTION network_control.finish_identifier_close(p_id uuid,p_actor uuid,p_expected integer,p_intent uuid)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE i inventory.resource_identifiers%ROWTYPE;r inventory.resources%ROWTYPE;b network_control.identifier_barriers%ROWTYPE;t timestamptz:=clock_timestamp();e uuid;
BEGIN
 PERFORM network_control._authorize(p_actor,'inventory_editor');i:=network_control._lock_identifier(p_id);
 SELECT * INTO STRICT r FROM inventory.resources WHERE id=i.resource_id;
 IF i.source_type<>'manual' THEN RAISE EXCEPTION 'MON_IDENTIFIER_READ_ONLY';END IF;
 IF p_expected>r.row_version OR (i.valid_until IS NULL AND p_expected<>r.row_version) THEN RAISE EXCEPTION 'MON_VERSION_CONFLICT';END IF;
 IF i.valid_until IS NOT NULL THEN RETURN jsonb_build_object('state','closed','row_version',r.row_version,'changed',false);END IF;
 IF r.administrative_state='archived' OR r.archived_at IS NOT NULL THEN RAISE EXCEPTION 'MON_RESOURCE_ARCHIVED';END IF;
 SELECT * INTO STRICT b FROM network_control.identifier_barriers WHERE identifier_id=p_id;
 IF b.status<>'closing' OR b.intent_id<>p_intent THEN RAISE EXCEPTION 'MON_CLOSE_INTENT_REQUIRED';END IF;
 IF EXISTS(SELECT FROM network_control.operations WHERE identifier_id=p_id AND status IN ('reserved','in_flight','uncertain')) THEN RAISE EXCEPTION 'MON_OPERATION_BUSY';END IF;
 t:=clock_timestamp();IF t<=i.valid_from OR t<r.updated_at OR r.row_version>=2147483646 THEN RAISE EXCEPTION 'MON_TEMPORAL_CONFLICT';END IF;
 UPDATE inventory.resource_identifiers SET valid_until=t,updated_at=t WHERE id=p_id;
 UPDATE inventory.resources SET row_version=row_version+1,updated_at=t WHERE id=r.id RETURNING * INTO r;
 e:=network_control._audit('inventory.identifier.closed',p_actor,p_id,jsonb_build_object('resource_id',r.id,'namespace',i.namespace,'normalized_value',i.normalized_value,'before',jsonb_build_object('valid_until',NULL),'after',jsonb_build_object('valid_until',t),'resource_row_version',r.row_version));
 UPDATE network_control.identifier_barriers SET status='closed',closed_at=t,event_id=e WHERE identifier_id=p_id;
 RETURN jsonb_build_object('state','closed','row_version',r.row_version,'changed',true);
END $$;

CREATE FUNCTION network_control.recover_abandoned(p_plan uuid,p_instance uuid,p_proof jsonb)
RETURNS text LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE i network_control.instances%ROWTYPE;old network_control.recovery_receipts%ROWTYPE;o network_control.operations%ROWTYPE;r monitoring.runs%ROWTYPE;
BEGIN
 IF session_user<>(SELECT admin_role FROM network_control.control WHERE id=1) THEN RAISE EXCEPTION 'NETWORK_ADMIN_REQUIRED' USING ERRCODE='42501';END IF;
 PERFORM pg_advisory_xact_lock(hashtextextended('MON/recovery/'||p_plan::text,0));
 SELECT * INTO old FROM network_control.recovery_receipts WHERE id=p_plan;
 IF FOUND THEN IF old.instance_id<>p_instance OR old.proof<>p_proof THEN RAISE EXCEPTION 'NETWORK_RECOVERY_CONFLICT';END IF;RETURN 'ALREADY_CLEAN';END IF;
 SELECT * INTO STRICT i FROM network_control.instances WHERE id=p_instance;
 IF NOT p_proof @> jsonb_build_object('instance_id',i.id,'host_id',i.host_id,'boot_id',i.boot_id,'os_pid',i.os_pid,'start_ticks',i.start_ticks,'owner_verified_dead',true) THEN RAISE EXCEPTION 'NETWORK_OWNER_PROOF_REQUIRED';END IF;
 IF EXISTS(SELECT FROM pg_stat_activity WHERE pid=i.backend_pid) THEN RAISE EXCEPTION 'NETWORK_PREVIOUS_SESSION_PRESENT';END IF;
 -- Group locks by class, not one full identifier chain at a time: two
 -- identifiers may share a Resource or an INV-ID address advisory key.
 FOR o IN SELECT DISTINCT ON(identifier_id) * FROM network_control.operations
  WHERE instance_id=i.id AND identifier_id IS NOT NULL AND status IN ('reserved','in_flight','uncertain') ORDER BY identifier_id LOOP
  PERFORM network_control._barrier(o.identifier_id);
 END LOOP;
 PERFORM pg_advisory_xact_lock(('x'||substr(encode(sha256(convert_to('["LiveNet/INV-ID-01","'||x.namespace||'","'||x.normalized_value||'"]','UTF8')),'hex'),1,16))::bit(64)::bigint)
 FROM (SELECT DISTINCT z.namespace,z.normalized_value FROM inventory.resource_identifiers z JOIN network_control.operations op_row ON op_row.identifier_id=z.id WHERE op_row.instance_id=i.id AND op_row.status IN ('reserved','in_flight','uncertain') ORDER BY 1,2) x;
 PERFORM 1 FROM inventory.resources res_row WHERE res_row.id IN (SELECT z.resource_id FROM inventory.resource_identifiers z JOIN network_control.operations op_row ON op_row.identifier_id=z.id WHERE op_row.instance_id=i.id) ORDER BY res_row.id FOR UPDATE;
 PERFORM 1 FROM inventory.resource_identifiers z WHERE z.id IN (SELECT identifier_id FROM network_control.operations WHERE instance_id=i.id) ORDER BY z.id FOR UPDATE;
 PERFORM 1 FROM monitoring.checks c WHERE c.id IN (SELECT res_row.check_id FROM monitoring.runs res_row WHERE res_row.instance_id=i.id) ORDER BY c.id FOR UPDATE;
 PERFORM 1 FROM monitoring.runs res_row WHERE res_row.instance_id=i.id ORDER BY res_row.id FOR UPDATE;
 PERFORM 1 FROM monitoring.states state_row WHERE state_row.check_id IN (SELECT res_row.check_id FROM monitoring.runs res_row WHERE res_row.instance_id=i.id) ORDER BY state_row.check_id,state_row.revision FOR UPDATE;
 PERFORM pg_advisory_xact_lock(701030115);
 FOR o IN SELECT * FROM network_control.operations WHERE instance_id=i.id AND status IN ('reserved','in_flight','uncertain') ORDER BY id LOOP
  UPDATE network_control.operations SET status='interrupted',closed_at=clock_timestamp(),closure_proof='owner_dead' WHERE id=o.id;
  IF o.run_id IS NOT NULL THEN
   SELECT * INTO STRICT r FROM monitoring.runs WHERE id=o.run_id;
   UPDATE monitoring.runs SET status='interrupted',finished_at=clock_timestamp() WHERE id=o.run_id;
   PERFORM monitoring._gap(r.check_id,r.revision,r.generation,r.sequence);
  END IF;
 END LOOP;
 UPDATE network_control.instances SET status='closed' WHERE id=i.id;
 INSERT INTO network_control.recovery_receipts VALUES(p_plan,p_instance,p_proof,clock_timestamp());
 PERFORM network_control._audit('network.recovery.completed',NULL,p_plan,jsonb_build_object('instance',i.id));
 RETURN 'RECOVERED';
END $$;

CREATE FUNCTION monitoring.read_state(p_check uuid)
RETURNS jsonb LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog AS $$
 SELECT jsonb_build_object('confirmed_state',s.confirmed_state,'last_processed_sequence',s.last_processed_sequence,
 'freshness',CASE WHEN s.last_eligible_completed_at IS NULL THEN 'never_observed' WHEN statement_timestamp()<s.last_eligible_completed_at THEN 'clock_uncertain' WHEN statement_timestamp()>=s.last_eligible_completed_at+(v.interval_seconds::bigint*3)*interval '1 second' THEN 'stale' ELSE 'fresh' END,
 'enabled',c.enabled,'revision',v.revision)
 FROM monitoring.checks c JOIN monitoring.check_versions v ON (v.check_id,v.revision)=(c.id,c.current_revision)
 JOIN monitoring.states s ON (s.check_id,s.revision)=(v.check_id,v.revision) WHERE c.id=p_check
$$;

CREATE FUNCTION monitoring._immutable() RETURNS trigger LANGUAGE plpgsql SET search_path=pg_catalog AS $$
BEGIN RAISE EXCEPTION 'MON_IMMUTABLE';END $$;
CREATE FUNCTION monitoring._monotonic() RETURNS trigger LANGUAGE plpgsql SET search_path=pg_catalog AS $$
BEGIN
 IF TG_TABLE_NAME='checks' THEN
  IF NEW.id<>OLD.id OR NEW.resource_id<>OLD.resource_id OR NEW.current_revision<OLD.current_revision OR NEW.row_version<OLD.row_version OR NEW.authorization_generation<OLD.authorization_generation THEN RAISE EXCEPTION 'MON_IDENTITY_OR_VERSION_REGRESSION';END IF;
 ELSIF TG_TABLE_NAME='schedule' THEN
  IF NEW.check_id<>OLD.check_id OR NEW.next_sequence<OLD.next_sequence OR NEW.generation<OLD.generation THEN RAISE EXCEPTION 'MON_SEQUENCE_REGRESSION';END IF;
 ELSIF TG_TABLE_NAME='states' THEN
  IF NEW.check_id<>OLD.check_id OR NEW.revision<>OLD.revision OR NEW.last_processed_sequence<OLD.last_processed_sequence OR NEW.generation<OLD.generation THEN RAISE EXCEPTION 'MON_WATERMARK_REGRESSION';END IF;
 END IF;
 RETURN NEW;
END $$;
CREATE FUNCTION network_control._operation_guard() RETURNS trigger LANGUAGE plpgsql SET search_path=pg_catalog AS $$
BEGIN
 IF ROW(NEW.id,NEW.domain,NEW.instance_id,NEW.epoch,NEW.run_id,NEW.job_id,NEW.identifier_id,NEW.namespace,NEW.target_ipv4,NEW.port,NEW.slot_no,NEW.created_at) IS DISTINCT FROM ROW(OLD.id,OLD.domain,OLD.instance_id,OLD.epoch,OLD.run_id,OLD.job_id,OLD.identifier_id,OLD.namespace,OLD.target_ipv4,OLD.port,OLD.slot_no,OLD.created_at) THEN RAISE EXCEPTION 'NETWORK_IMMUTABLE_BINDING';END IF;
 IF OLD.status IN ('closed','interrupted') AND NEW IS DISTINCT FROM OLD THEN RAISE EXCEPTION 'NETWORK_TERMINAL_IMMUTABLE';END IF;
 IF NEW.status='reserved' AND OLD.status<>'reserved' THEN RAISE EXCEPTION 'NETWORK_PERMISSION_REPLAY';END IF;
 RETURN NEW;
END $$;
CREATE FUNCTION network_control._closed_identifier_guard() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE until_at timestamptz;
BEGIN
 SELECT valid_until INTO until_at FROM inventory.resource_identifiers WHERE id=NEW.id;
 IF until_at IS NOT NULL AND (NEW.source_type='manual' OR EXISTS(SELECT FROM monitoring.check_versions WHERE identifier_id=NEW.id)) THEN
  IF NOT EXISTS(SELECT FROM network_control.identifier_barriers WHERE identifier_id=NEW.id AND status='closed' AND closed_at=until_at)
   OR EXISTS(SELECT FROM network_control.operations WHERE identifier_id=NEW.id AND status IN ('reserved','in_flight','uncertain')) THEN RAISE EXCEPTION 'NETWORK_C2_REQUIRED';END IF;
 END IF;RETURN NULL;
END $$;
CREATE CONSTRAINT TRIGGER trg_mon_identifier_close AFTER UPDATE OF valid_until ON inventory.resource_identifiers
 DEFERRABLE INITIALLY DEFERRED FOR EACH ROW WHEN (OLD.valid_until IS DISTINCT FROM NEW.valid_until AND NEW.identifier_type IN ('ipv4','IPv4')) EXECUTE FUNCTION network_control._closed_identifier_guard();
CREATE TRIGGER trg_operation_guard BEFORE UPDATE ON network_control.operations FOR EACH ROW EXECUTE FUNCTION network_control._operation_guard();
CREATE TRIGGER trg_check_monotonic BEFORE UPDATE ON monitoring.checks FOR EACH ROW EXECUTE FUNCTION monitoring._monotonic();
CREATE TRIGGER trg_schedule_monotonic BEFORE UPDATE ON monitoring.schedule FOR EACH ROW EXECUTE FUNCTION monitoring._monotonic();
CREATE TRIGGER trg_state_monotonic BEFORE UPDATE ON monitoring.states FOR EACH ROW EXECUTE FUNCTION monitoring._monotonic();
CREATE TRIGGER trg_versions_immutable BEFORE UPDATE OR DELETE ON monitoring.check_versions FOR EACH ROW EXECUTE FUNCTION monitoring._immutable();
CREATE TRIGGER trg_results_immutable BEFORE UPDATE OR DELETE ON monitoring.results FOR EACH ROW EXECUTE FUNCTION monitoring._immutable();
CREATE TRIGGER trg_transitions_immutable BEFORE UPDATE OR DELETE ON monitoring.transitions FOR EACH ROW EXECUTE FUNCTION monitoring._immutable();
CREATE TRIGGER trg_receipts_immutable BEFORE UPDATE OR DELETE ON monitoring.command_receipts FOR EACH ROW EXECUTE FUNCTION monitoring._immutable();
CREATE TRIGGER trg_recovery_immutable BEFORE UPDATE OR DELETE ON network_control.recovery_receipts FOR EACH ROW EXECUTE FUNCTION monitoring._immutable();

CREATE FUNCTION monitoring._run_guard() RETURNS trigger LANGUAGE plpgsql SET search_path=pg_catalog AS $$
BEGIN
 IF ROW(NEW.id,NEW.check_id,NEW.revision,NEW.generation,NEW.sequence,NEW.scheduled_for,NEW.instance_id,NEW.epoch,NEW.created_at) IS DISTINCT FROM ROW(OLD.id,OLD.check_id,OLD.revision,OLD.generation,OLD.sequence,OLD.scheduled_for,OLD.instance_id,OLD.epoch,OLD.created_at) THEN RAISE EXCEPTION 'MON_RUN_IDENTITY_IMMUTABLE';END IF;
 IF OLD.status IN ('completed','interrupted','skipped_capacity','skipped_overlap') AND NEW IS DISTINCT FROM OLD THEN RAISE EXCEPTION 'MON_RUN_TERMINAL_IMMUTABLE';END IF;
 RETURN NEW;
END $$;
CREATE TRIGGER trg_run_guard BEFORE UPDATE ON monitoring.runs FOR EACH ROW EXECUTE FUNCTION monitoring._run_guard();
CREATE FUNCTION network_control._identifier_binding_guard() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
BEGIN
 IF ROW(NEW.id,NEW.resource_id,NEW.identifier_type,NEW.normalized_value,NEW.namespace) IS DISTINCT FROM ROW(OLD.id,OLD.resource_id,OLD.identifier_type,OLD.normalized_value,OLD.namespace)
 AND EXISTS(SELECT FROM monitoring.check_versions WHERE identifier_id=OLD.id) THEN RAISE EXCEPTION 'MON_REFERENCED_IDENTIFIER_IMMUTABLE';END IF;
 RETURN NEW;
END $$;
CREATE TRIGGER trg_mon_identifier_binding BEFORE UPDATE ON inventory.resource_identifiers FOR EACH ROW EXECUTE FUNCTION network_control._identifier_binding_guard();

-- Delimited, read-only receipts for independent controller confirmation.
-- Never reconstructs a transient permit or grants EXECUTE on internal helpers.
CREATE FUNCTION network_control.inspect_operation(p_id uuid,p_instance uuid)
RETURNS jsonb LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE i network_control.instances%ROWTYPE;o network_control.operations%ROWTYPE;
 r monitoring.runs%ROWTYPE;c monitoring.checks%ROWTYPE;v monitoring.check_versions%ROWTYPE;live boolean:=true;valid boolean;
BEGIN
 i:=network_control._leader(p_instance,false);
 SELECT * INTO o FROM network_control.operations WHERE id=p_id AND instance_id=i.id;
 IF NOT FOUND THEN RETURN NULL;END IF;
 BEGIN PERFORM network_control._leader(p_instance);EXCEPTION WHEN raise_exception THEN live:=false;END;
 valid:=live AND o.epoch=i.epoch AND COALESCE(network_control._allowed(o.namespace,o.target_ipv4,o.port),false);
 IF o.domain='monitoring' THEN
  SELECT * INTO STRICT r FROM monitoring.runs WHERE id=o.run_id;
  SELECT * INTO STRICT c FROM monitoring.checks WHERE id=r.check_id;
  SELECT * INTO STRICT v FROM monitoring.check_versions WHERE check_id=r.check_id AND revision=r.revision;
  valid:=valid AND c.enabled AND c.blocked_reason IS NULL AND c.current_revision=r.revision AND c.authorization_generation=r.generation
    AND EXISTS(SELECT FROM inventory.resources WHERE id=c.resource_id AND administrative_state='active' AND archived_at IS NULL)
    AND EXISTS(SELECT FROM inventory.resource_identifiers WHERE id=o.identifier_id AND valid_until IS NULL AND valid_from<=statement_timestamp())
    AND EXISTS(SELECT FROM network_control.identifier_barriers WHERE identifier_id=o.identifier_id AND status='open');
 ELSE
  valid:=valid AND EXISTS(SELECT FROM discovery.jobs WHERE id=o.job_id AND status='running' AND policy->>'network_namespace'=o.namespace);
 END IF;
 RETURN to_jsonb(o)||jsonb_build_object('authoritative',valid,'revision',r.revision,'generation',r.generation,
 'sequence',r.sequence,'timeout_ms',v.timeout_ms,'result_id',(SELECT id FROM monitoring.results WHERE operation_id=o.id));
END $$;
REVOKE ALL ON FUNCTION network_control.inspect_operation(uuid,uuid) FROM PUBLIC;

CREATE FUNCTION network_control.inspect_identifier(p_id uuid,p_actor uuid)
RETURNS jsonb LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path=pg_catalog AS $$
BEGIN
 PERFORM network_control._authorize(p_actor,'inventory_editor');
 RETURN jsonb_build_object('barrier',(SELECT to_jsonb(b) FROM network_control.identifier_barriers b WHERE identifier_id=p_id),
 'pending',COALESCE((SELECT jsonb_agg(jsonb_build_object('operation_id',id,'instance_id',instance_id)) FROM network_control.operations
 WHERE identifier_id=p_id AND status IN ('reserved','in_flight','uncertain')),'[]'::jsonb));
END $$;
REVOKE ALL ON FUNCTION network_control.inspect_identifier(uuid,uuid) FROM PUBLIC;

CREATE FUNCTION network_control.inspect_recovery(p_plan uuid)
RETURNS jsonb LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path=pg_catalog AS $$
BEGIN
 IF session_user<>(SELECT admin_role FROM network_control.control WHERE id=1) THEN RAISE EXCEPTION 'NETWORK_ADMIN_REQUIRED' USING ERRCODE='42501';END IF;
 RETURN (SELECT to_jsonb(r) FROM network_control.recovery_receipts r WHERE id=p_plan);
END $$;
REVOKE ALL ON FUNCTION network_control.inspect_recovery(uuid) FROM PUBLIC;

-- Stage 4 registration confirmation: own domain and live session lease only.
CREATE FUNCTION network_control.inspect_instance(p_instance uuid)
RETURNS jsonb LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path=pg_catalog AS $$
BEGIN
 RETURN to_jsonb(network_control._leader(p_instance));
END $$;
REVOKE ALL ON FUNCTION network_control.inspect_instance(uuid) FROM PUBLIC;

-- Worker-only identity pinning, without granting the login pg_control_system.
CREATE FUNCTION network_control.storage_identity()
RETURNS jsonb LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path=pg_catalog AS $$
BEGIN
 PERFORM network_control._domain('monitoring');
 RETURN jsonb_build_object('database',current_database(),'principal',session_user,
 'system_identifier',(pg_control_system()).system_identifier::text,
 'application',(SELECT version_num FROM public.alembic_version),
 'security',(SELECT version_num FROM public.alembic_security_version),
 'unsafe_role',(SELECT rolsuper OR rolcreatedb OR rolcreaterole OR rolreplication OR rolbypassrls
 OR EXISTS(SELECT FROM pg_auth_members WHERE member=r.oid)
 OR EXISTS(SELECT FROM pg_shdepend WHERE refclassid='pg_authid'::regclass AND refobjid=r.oid AND deptype='o')
 OR EXISTS(SELECT FROM pg_namespace n WHERE n.nspname IN ('public','monitoring','network_control','inventory','discovery','security','audit') AND has_schema_privilege(r.oid,n.oid,'CREATE'))
 OR EXISTS(SELECT FROM pg_database d WHERE d.datname=current_database() AND (d.datdba=r.oid OR has_database_privilege(r.oid,d.oid,'CREATE') OR has_database_privilege(r.oid,d.oid,'TEMP')))
 FROM pg_roles r WHERE rolname=session_user));
END $$;
REVOKE ALL ON FUNCTION network_control.storage_identity() FROM PUBLIC;

CREATE FUNCTION monitoring.scheduler_snapshot(p_instance uuid)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE t timestamptz:=clock_timestamp();i network_control.instances%ROWTYPE;
BEGIN
 i:=network_control._leader(p_instance);
 IF i.domain<>'monitoring' THEN RAISE EXCEPTION 'MON_WORKER_REQUIRED';END IF;
 IF (SELECT paused FROM network_control.control WHERE id=1) THEN RAISE EXCEPTION 'NETWORK_NOT_ALLOWED_OR_PAUSED';END IF;
 IF EXISTS(SELECT FROM monitoring.schedule s JOIN monitoring.checks c ON c.id=s.check_id
 WHERE c.enabled AND (s.anchor_at>t OR s.last_slot>t)) THEN RAISE EXCEPTION 'MON_CLOCK_UNCERTAIN';END IF;
 RETURN jsonb_build_object('observed_at',t,'checks',COALESCE((SELECT jsonb_agg(x.check_id ORDER BY x.next_due_at,x.check_id) FROM (
 SELECT s.check_id,s.next_due_at FROM monitoring.schedule s JOIN monitoring.checks c ON c.id=s.check_id
 JOIN monitoring.check_versions v ON (v.check_id,v.revision)=(c.id,c.current_revision)
 JOIN inventory.resource_identifiers z ON z.id=v.identifier_id
 JOIN inventory.resources res ON res.id=c.resource_id
 LEFT JOIN network_control.identifier_barriers b ON b.identifier_id=z.id
 WHERE c.enabled AND c.blocked_reason IS NULL AND s.generation=c.authorization_generation
 AND s.next_due_at<=t AND z.valid_until IS NULL AND z.valid_from<=t
 AND res.administrative_state='active' AND res.archived_at IS NULL
 AND (b.status IS NULL OR b.status='open')
 AND NOT EXISTS(SELECT FROM monitoring.runs r WHERE r.check_id=c.id AND r.status IN ('admitted','running','uncertain'))
 ORDER BY s.next_due_at,s.check_id LIMIT 10) x),'[]'::jsonb));
END $$;
REVOKE ALL ON FUNCTION monitoring.scheduler_snapshot(uuid) FROM PUBLIC;

CREATE FUNCTION network_control.retire_instance(p_instance uuid)
RETURNS void LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE i network_control.instances%ROWTYPE;
BEGIN
 i:=network_control._leader(p_instance,false);
 PERFORM pg_advisory_xact_lock(701030115);
 IF i.status='closed' THEN RETURN;END IF;
 PERFORM network_control._leader(p_instance);
 IF EXISTS(SELECT FROM network_control.operations WHERE instance_id=p_instance AND status IN ('reserved','in_flight','uncertain')) THEN RAISE EXCEPTION 'NETWORK_OPERATION_BUSY';END IF;
 UPDATE network_control.instances SET status='closed' WHERE id=p_instance;
END $$;
REVOKE ALL ON FUNCTION network_control.retire_instance(uuid) FROM PUBLIC;

CREATE FUNCTION network_control.confirm_retired(p_instance uuid)
RETURNS boolean LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE i network_control.instances%ROWTYPE;
BEGIN
 i:=network_control._leader(p_instance,false);
 RETURN i.status='closed' AND NOT EXISTS(SELECT FROM network_control.operations WHERE instance_id=p_instance AND status IN ('reserved','in_flight','uncertain'));
END $$;
REVOKE ALL ON FUNCTION network_control.confirm_retired(uuid) FROM PUBLIC;

-- HTTP envelope: raw validated partial payload + canonical action/path/version.
-- Inner storage commands retain their original audit and receipt, atomically.
CREATE FUNCTION monitoring.http_command(p_resource uuid,p_check uuid,p_actor uuid,p_key uuid,p_action text,p_body jsonb,p_expected bigint)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE role_name text;payload jsonb;response jsonb;inner_key uuid:=gen_random_uuid();cid uuid;
 c monitoring.checks%ROWTYPE;v monitoring.check_versions%ROWTYPE;cfg jsonb;e uuid;
BEGIN
 role_name:=CASE WHEN p_action IN ('create','patch') THEN 'monitoring_editor' WHEN p_action IN ('enable','disable') THEN 'monitoring_operator' END;
 IF role_name IS NULL THEN RAISE EXCEPTION 'MON_INVALID_CONFIGURATION';END IF;
 PERFORM network_control._authorize(p_actor,role_name);
 IF p_action<>'create' AND NOT EXISTS(SELECT FROM monitoring.checks WHERE id=p_check AND resource_id=p_resource) THEN RAISE EXCEPTION 'MON_NOT_FOUND';END IF;
 payload:=jsonb_build_object('check',p_check,'body',p_body,'expected',p_expected);
 response:=monitoring._receipt(p_actor,p_key,'http:'||p_action,p_resource,p_check,payload);
 IF response IS NOT NULL THEN RETURN response;END IF;
 IF jsonb_typeof(p_body) IS DISTINCT FROM 'object' OR (p_action<>'create' AND (p_expected IS NULL OR p_expected<1)) THEN RAISE EXCEPTION 'MON_INVALID_CONFIGURATION';END IF;
 -- Preserve canonical barrier/address/resource lock ordering, then check lifecycle.
 IF p_action='create' THEN
  PERFORM network_control._lock_identifier((p_body->>'identifier_id')::uuid);
 ELSE
  SELECT * INTO STRICT c FROM monitoring.checks WHERE id=p_check;
  SELECT * INTO STRICT v FROM monitoring.check_versions WHERE check_id=c.id AND revision=c.current_revision;
  PERFORM network_control._lock_identifier(COALESCE((p_body->>'identifier_id')::uuid,v.identifier_id));
 END IF;
 IF EXISTS(SELECT FROM inventory.resources WHERE id=p_resource AND (administrative_state='archived' OR archived_at IS NOT NULL)) THEN RAISE EXCEPTION 'MON_RESOURCE_ARCHIVED';END IF;
 IF p_action='enable' AND (SELECT paused FROM network_control.control WHERE id=1) THEN RAISE EXCEPTION 'NETWORK_NOT_ALLOWED_OR_PAUSED';END IF;
 IF p_action='create' THEN
  cid:=gen_random_uuid();response:=monitoring.create_check(cid,p_resource,p_actor,inner_key,p_body);
 ELSE
  cid:=p_check;
  SELECT * INTO STRICT c FROM monitoring.checks WHERE id=cid;
  IF EXISTS(SELECT FROM inventory.resources WHERE id=p_resource AND (administrative_state='archived' OR archived_at IS NOT NULL)) THEN RAISE EXCEPTION 'MON_RESOURCE_ARCHIVED';END IF;
  IF p_action='patch' THEN
   SELECT * INTO STRICT v FROM monitoring.check_versions WHERE check_id=cid AND revision=c.current_revision;
   cfg:=jsonb_build_object('identifier_id',v.identifier_id,'namespace',v.namespace,'port',v.port,'interval_seconds',v.interval_seconds,'timeout_ms',v.timeout_ms)||p_body;
   response:=monitoring.edit_check(cid,p_actor,inner_key,p_expected,cfg);
  ELSE
   IF p_body<>'{}'::jsonb THEN RAISE EXCEPTION 'MON_INVALID_CONFIGURATION';END IF;
   response:=monitoring.set_enabled(cid,p_actor,inner_key,p_expected,p_action='enable');
  END IF;
 END IF;
 SELECT event_id INTO STRICT e FROM monitoring.command_receipts WHERE actor_id=p_actor AND request_id=inner_key;
 INSERT INTO monitoring.command_receipts VALUES(p_actor,p_key,cid,
 encode(sha256(convert_to(jsonb_build_array('http:'||p_action,p_resource,payload)::text,'UTF8')),'hex'),
 'http:'||p_action,response,e,clock_timestamp());
 RETURN response;
END $$;
REVOKE ALL ON FUNCTION monitoring.http_command(uuid,uuid,uuid,uuid,text,jsonb,bigint) FROM PUBLIC;

CREATE FUNCTION monitoring.check_view(p_check uuid)
RETURNS jsonb LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog AS $$
 SELECT to_jsonb(c)||jsonb_build_object('identifier_id',v.identifier_id,'namespace',v.namespace,'ipv4',host(v.target_ipv4),
 'port',v.port,'interval_seconds',v.interval_seconds,'timeout_ms',v.timeout_ms,'revision',v.revision,
 'confirmed_state',s.confirmed_state,'failure_count',s.failure_count,'success_count',s.success_count,
 'last_processed_sequence',s.last_processed_sequence,'last_observation_at',s.last_eligible_completed_at,
 'freshness',monitoring.read_state(c.id)->>'freshness',
 'operational_condition',CASE WHEN NOT c.enabled THEN 'disabled'
 WHEN res.administrative_state<>'active' OR res.archived_at IS NOT NULL OR c.blocked_reason='resource_rearm_required' THEN 'blocked_resource'
 WHEN z.valid_until IS NOT NULL OR z.valid_from>statement_timestamp() OR b.status IN ('closing','closed') THEN 'blocked_target'
 WHEN c.blocked_reason IS NOT NULL OR ctl.paused OR NOT EXISTS(SELECT FROM network_control.instances i WHERE i.domain='monitoring' AND i.status='ready'
 AND EXISTS(SELECT FROM pg_locks l WHERE l.locktype='advisory' AND l.granted AND l.pid=i.backend_pid AND l.classid::bigint=0 AND l.objid::bigint=701030114 AND l.objsubid=1)
 AND EXISTS(SELECT FROM pg_locks l WHERE l.locktype='advisory' AND l.granted AND l.pid=i.backend_pid AND l.objsubid=1 AND l.classid::bigint=((hashtextextended('MON/instance/'||i.id::text,0)>>32)&4294967295) AND l.objid::bigint=(hashtextextended('MON/instance/'||i.id::text,0)&4294967295))) THEN 'blocked_controller'
 ELSE 'ready' END,
 'last_result',(SELECT to_jsonb(r) FROM monitoring.results r WHERE r.check_id=c.id AND r.revision=v.revision ORDER BY r.completed_at DESC,r.id DESC LIMIT 1))
 FROM monitoring.checks c JOIN monitoring.check_versions v ON (v.check_id,v.revision)=(c.id,c.current_revision)
 JOIN monitoring.states s ON (s.check_id,s.revision)=(v.check_id,v.revision)
 JOIN inventory.resources res ON res.id=c.resource_id JOIN inventory.resource_identifiers z ON z.id=v.identifier_id
 LEFT JOIN network_control.identifier_barriers b ON b.identifier_id=z.id CROSS JOIN network_control.control ctl
 WHERE c.id=p_check AND ctl.id=1
$$;
REVOKE ALL ON FUNCTION monitoring.check_view(uuid) FROM PUBLIC;

CREATE FUNCTION monitoring._resource_rearm() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE c monitoring.checks%ROWTYPE;
BEGIN
 IF NEW.administrative_state='active' AND NEW.archived_at IS NULL THEN RETURN NEW;END IF;
 FOR c IN UPDATE monitoring.checks SET blocked_reason='resource_rearm_required',row_version=row_version+1,
 authorization_generation=authorization_generation+1,updated_at=clock_timestamp()
 WHERE resource_id=NEW.id AND enabled AND blocked_reason IS NULL RETURNING * LOOP
  UPDATE monitoring.schedule SET generation=c.authorization_generation WHERE check_id=c.id;
  UPDATE monitoring.states SET generation=c.authorization_generation,failure_count=0,success_count=0,
  last_processed_sequence=greatest(last_processed_sequence,(SELECT next_sequence-1 FROM monitoring.schedule WHERE check_id=c.id)),updated_at=clock_timestamp()
  WHERE check_id=c.id AND revision=c.current_revision;
  PERFORM network_control._audit('monitoring.check.blocked',NULL,c.id,jsonb_build_object('reason','resource_rearm_required','resource_id',NEW.id));
 END LOOP;
 RETURN NEW;
END $$;
CREATE TRIGGER trg_monitoring_resource_rearm AFTER UPDATE OF administrative_state,archived_at ON inventory.resources
FOR EACH ROW WHEN (OLD.administrative_state IS DISTINCT FROM NEW.administrative_state OR OLD.archived_at IS DISTINCT FROM NEW.archived_at)
EXECUTE FUNCTION monitoring._resource_rearm();
REVOKE ALL ON FUNCTION monitoring._resource_rearm() FROM PUBLIC;

-- Standard runtime bootstrap contract, no grants on SID catalog to its login.
CREATE FUNCTION network_control.runtime_contract(p_namespace text)
RETURNS jsonb LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path=pg_catalog AS $$
BEGIN
 PERFORM network_control._domain('discovery');
 RETURN jsonb_build_object('database',current_database(),'system_identifier',(pg_control_system()).system_identifier::text,
 'application',(SELECT version_num FROM public.alembic_version),'security',(SELECT version_num FROM public.alembic_security_version),
 'runtime_role',(SELECT runtime_role FROM network_control.control WHERE id=1),
 'paused',(SELECT paused FROM network_control.control WHERE id=1),
 'binding',(SELECT policy->p_namespace FROM network_control.control WHERE id=1));
END $$;
REVOKE ALL ON FUNCTION network_control.runtime_contract(text) FROM PUBLIC;

CREATE FUNCTION network_control.rollback_clear()
RETURNS boolean LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path=pg_catalog AS $$
BEGIN
 PERFORM network_control._domain('discovery');
 RETURN (SELECT paused FROM network_control.control WHERE id=1)
 AND NOT EXISTS(SELECT FROM discovery.jobs WHERE status IN ('queued','running','cancelling'))
 AND NOT EXISTS(SELECT FROM network_control.operations WHERE status IN ('reserved','in_flight','uncertain'))
 AND NOT EXISTS(SELECT FROM monitoring.runs WHERE status IN ('admitted','running','uncertain'))
 AND NOT EXISTS(SELECT FROM network_control.identifier_barriers WHERE status='closing')
 AND NOT EXISTS(SELECT FROM pg_locks WHERE locktype='advisory' AND granted AND classid::bigint=0 AND objsubid=1
 AND objid::bigint IN (701030113,701030114) AND database=(SELECT oid FROM pg_database WHERE datname=current_database()));
END $$;
REVOKE ALL ON FUNCTION network_control.rollback_clear() FROM PUBLIC;

CREATE FUNCTION network_control.identifier_state(p_id uuid)
RETURNS text LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog AS $$
 SELECT CASE WHEN i.valid_until IS NOT NULL THEN 'closed' ELSE COALESCE(b.status,'open') END
 FROM inventory.resource_identifiers i LEFT JOIN network_control.identifier_barriers b ON b.identifier_id=i.id
 WHERE i.id=p_id
$$;
REVOKE ALL ON FUNCTION network_control.identifier_state(uuid) FROM PUBLIC;
