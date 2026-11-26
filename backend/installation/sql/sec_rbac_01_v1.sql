-- SEC-RBAC-01: bounded role administration, no bootstrap or implicit grants.
CREATE FUNCTION security._rbac_view(p_target uuid)
RETURNS jsonb LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog AS $$
 SELECT jsonb_build_object('user_id',u.id,'login',u.login,'status',u.status,
 'roles',COALESCE((SELECT jsonb_agg(g.role ORDER BY g.role) FROM security.global_role_grants g WHERE g.user_id=u.id AND g.scope_type='global' AND g.scope_id IS NULL),'[]'::jsonb),
 'revision',encode(sha256(convert_to(COALESCE((SELECT jsonb_agg(jsonb_build_array(g.id,g.role) ORDER BY g.role,g.id)::text FROM security.global_role_grants g WHERE g.user_id=u.id AND g.scope_type='global' AND g.scope_id IS NULL),'[]'),'UTF8')),'hex'))
 FROM security.local_users u WHERE u.id=p_target
$$;
REVOKE ALL ON FUNCTION security._rbac_view(uuid) FROM PUBLIC;

CREATE FUNCTION security.read_user_roles(p_actor uuid,p_target uuid)
RETURNS jsonb LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE result jsonb;
BEGIN
 IF NOT EXISTS(SELECT FROM security.local_users u JOIN security.global_role_grants g ON g.user_id=u.id
 WHERE u.id=p_actor AND u.status='active' AND g.role='security_admin' AND g.scope_type='global' AND g.scope_id IS NULL)
 THEN RAISE EXCEPTION 'RBAC_FORBIDDEN' USING ERRCODE='42501';END IF;
 result:=security._rbac_view(p_target);
 IF result IS NULL THEN RAISE EXCEPTION 'RBAC_USER_NOT_FOUND';END IF;
 RETURN result;
END $$;
REVOKE ALL ON FUNCTION security.read_user_roles(uuid,uuid) FROM PUBLIC;

CREATE FUNCTION security.change_user_role(p_actor uuid,p_target uuid,p_role text,p_action text,p_expected text)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE before_view jsonb;after_view jsonb;grant_id uuid;event_id uuid;changed boolean:=false;
BEGIN
 -- One canonical lock serializes authority revocation and the last-admin count.
 PERFORM pg_advisory_xact_lock(hashtextextended('LiveNet/SEC-RBAC-01/administration',0));
 PERFORM 1 FROM security.local_users WHERE id IN (p_actor,p_target) ORDER BY id FOR UPDATE;
 before_view:=security.read_user_roles(p_actor,p_target); -- rechecks authority AFTER locks
 IF p_action IS NULL OR p_action NOT IN ('grant','revoke') OR p_role IS NULL OR p_role NOT IN
 ('inventory_reader','inventory_editor','monitoring_reader','monitoring_editor','monitoring_operator','security_admin')
 THEN RAISE EXCEPTION 'RBAC_INVALID_ROLE';END IF;
 IF p_expected IS NULL OR p_expected IS DISTINCT FROM before_view->>'revision' THEN RAISE EXCEPTION 'RBAC_VERSION_CONFLICT';END IF;
 SELECT id INTO grant_id FROM security.global_role_grants WHERE user_id=p_target AND role=p_role AND scope_type='global' AND scope_id IS NULL;
 IF p_action='grant' AND grant_id IS NULL THEN
  IF p_actor=p_target THEN RAISE EXCEPTION 'RBAC_SELF_ELEVATION' USING ERRCODE='42501';END IF;
  grant_id:=gen_random_uuid();
  INSERT INTO security.global_role_grants(id,user_id,role,scope_type,scope_id,created_at)
  VALUES(grant_id,p_target,p_role,'global',NULL,clock_timestamp());changed:=true;
 ELSIF p_action='revoke' AND grant_id IS NOT NULL THEN
  IF p_role='security_admin' AND before_view->>'status'='active' AND
  (SELECT count(*) FROM security.local_users u JOIN security.global_role_grants g ON g.user_id=u.id
   WHERE u.status='active' AND g.role='security_admin' AND g.scope_type='global' AND g.scope_id IS NULL)<=1
  THEN RAISE EXCEPTION 'RBAC_LAST_ADMIN';END IF;
  DELETE FROM security.global_role_grants WHERE id=grant_id;changed:=true;
 END IF;
 after_view:=security._rbac_view(p_target);
 IF changed THEN
  event_id:=gen_random_uuid();
  INSERT INTO audit.events(id,occurred_at,actor_type,actor_id,action,entity_type,entity_id,outcome,changes,context)
  VALUES(event_id,clock_timestamp(),'user',p_actor,
   CASE WHEN p_action='grant' THEN 'security.role.granted' ELSE 'security.role.revoked' END,
   'security.global_role_grant',grant_id,'success',
   jsonb_build_object('user_id',p_target,'role',p_role,'scope_type','global',
    'before_roles',before_view->'roles','after_roles',after_view->'roles',
    'before_revision',before_view->>'revision','after_revision',after_view->>'revision'),
   jsonb_build_object('method','SEC-RBAC-01'));
 END IF;
 RETURN after_view||jsonb_build_object('changed',changed,'audit_event_id',event_id);
END $$;
REVOKE ALL ON FUNCTION security.change_user_role(uuid,uuid,text,text,text) FROM PUBLIC;
