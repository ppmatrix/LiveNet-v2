CREATE OR REPLACE FUNCTION network_control._monitoring_allowed(p_namespace text,p_ip inet,p_port integer)
RETURNS boolean LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog AS $$
 SELECT CASE WHEN scoped.value IS NULL THEN network_control._allowed(p_namespace,p_ip,p_port)
 ELSE NOT c.paused AND family(p_ip)=4 AND masklen(p_ip)=32 AND EXISTS(
  SELECT FROM jsonb_each(scoped.value) entry(cidr,ports)
  WHERE entry.ports @> jsonb_build_array(p_port) AND p_ip <<= entry.cidr::inet
  AND (masklen(entry.cidr::inet)>=31 OR (host(p_ip)<>host(network(entry.cidr::inet)) AND host(p_ip)<>host(broadcast(entry.cidr::inet))))
 ) END
 FROM network_control.control c
 CROSS JOIN LATERAL (SELECT c.policy->'$monitoring_scope'->p_namespace) scoped(value)
 WHERE c.id=1
$$;
