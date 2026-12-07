"""Install a STAGING Monitoring-only network/port map on the pinned database."""
from ipaddress import IPv4Network
import json
from pathlib import Path
import re

from sqlalchemy import text

from app.monitoring.targets import PRIVATE_NETWORKS
from installation import require
from installation.discovery_portal import CONTROLLER
from installation.monitoring_portal import AUTHORIZE, PILOT
from installation.monitoring_storage import OWNERS, storage_revisions
from installation.rbac_contract import RBAC_SELF_GRANT_REVISION
from installation.runner import Journal, locked, runtime_privileges

SQL = Path(__file__).parent / "sql"


def parse_scope(entries):
    scope = {}
    for entry in entries:
        network, sep, value = entry.partition("=")
        require(sep and re.fullmatch(r"[1-9][0-9]{0,4}", value) and int(value)<=65535,
                "STAGING_MONITORING_SCOPE_PORT")
        cidr = IPv4Network(network, strict=True)
        require(any(cidr.subnet_of(parent) for parent in PRIVATE_NETWORKS), "STAGING_MONITORING_SCOPE_PRIVATE")
        scope.setdefault(str(cidr), set()).add(int(value))
    require(scope, "STAGING_MONITORING_SCOPE_REQUIRED")
    return {network:sorted(ports) for network, ports in sorted(scope.items())}


def scope_allows(scope, ip, port):
    from app.monitoring.api import address_allowed
    return any(port in ports and address_allowed({'networks':[network]},ip) for network,ports in scope.items())


def source_function(source, signature):
    name = signature.split("(",1)[0]
    return re.search(rf"CREATE (?:OR REPLACE )?FUNCTION {re.escape(name)}\(.*?\$\$;",source,re.S).group()


def replacements():
    historical = (SQL / "mon_disp_01_v1_functions.sql").read_text()
    for signature,(allowed,domain,alternate) in CONTROLLER.items():
        name = "network_control." + signature
        original = source_function(historical,name)
        call = "network_control." + allowed
        expression = f"CASE WHEN {domain}='discovery' THEN network_control.{alternate} ELSE {call} END"
        configured = original.replace(call,expression)
        yield name,configured,configured.replace("ELSE network_control._allowed(", "ELSE network_control._monitoring_allowed(")
    signature = "monitoring.set_enabled(uuid,uuid,uuid,bigint,boolean)"
    original = source_function(historical,signature)
    yield signature,original,original.replace("network_control._allowed(","network_control._monitoring_allowed(")
    original = source_function((SQL / "monitoring_portal_targets.sql").read_text(),AUTHORIZE)
    yield AUTHORIZE,original,original.replace("network_control._allowed(","network_control._monitoring_allowed(")
    signature = "network_control.runtime_contract(text)"
    original = source_function(historical,signature)
    entry = "'binding',(SELECT policy->p_namespace FROM network_control.control WHERE id=1)"
    yield signature,original,original.replace(entry,entry+""",
 'monitoring_scope',(SELECT policy->'$monitoring_scope'->p_namespace FROM network_control.control WHERE id=1)""")


def install_scope(settings, namespace, scope, targets, *, reconcile_egress=None):
    require(settings.values["environment"]=="STAGING" and namespace=="staging","STAGING_MONITORING_SCOPE_INSTANCE")
    require(not Journal(settings).marker.exists(),"RECONCILE_PREVIOUS_OPERATION_FIRST")
    require(all(ns==namespace and scope_allows(scope,ip,port) for ns,ip,port in targets.values()),
            "STAGING_MONITORING_SCOPE_LEGACY_TARGET")
    with locked(settings,"admin") as (connection,_), connection.begin():
        connection.execute(text("SET LOCAL lock_timeout='3s'"))
        connection.execute(text("SET LOCAL statement_timeout='10s'"))
        require(storage_revisions(connection)==dict(application="d003a01a7230",security=RBAC_SELF_GRANT_REVISION),
                "STAGING_REVISIONS")
        runtime_privileges(connection,settings)
        connection.execute(text("SELECT pg_advisory_xact_lock(701030112),pg_advisory_xact_lock(701030115)"))
        require(connection.execute(text("""SELECT NOT EXISTS(SELECT FROM network_control.instances
            WHERE domain='monitoring' AND status<>'closed') AND NOT EXISTS(SELECT FROM network_control.operations
            WHERE status IN ('reserved','in_flight','uncertain')) AND NOT EXISTS(SELECT FROM discovery.jobs
            WHERE status IN ('queued','running','cancelling')) AND EXISTS(SELECT FROM network_control.control
            WHERE id=1 AND NOT paused AND policy->'$discovery_portal'->:ns IS NOT NULL)
            AND to_regprocedure(:pilot) IS NOT NULL"""), {'ns':namespace,'pilot':PILOT}).scalar_one(),
            "STAGING_MONITORING_SCOPE_REQUIRES_DRAIN_AND_DISCOVERY_POLICY")
        for signature,old,new in replacements():
            live = connection.execute(text("SELECT prosrc FROM pg_proc WHERE oid=to_regprocedure(:name)"),
                                      {'name':signature}).scalar_one_or_none()
            require(old!=new and live in (old.split("$$")[1],new.split("$$")[1]),"STAGING_MONITORING_SCOPE_CATALOG")
        connection.connection.driver_connection.execute((SQL / "monitoring_scope.sql").read_text())
        net = connection.dialect.identifier_preparer.quote(OWNERS[1])
        mon = connection.dialect.identifier_preparer.quote(OWNERS[0])
        fn = "network_control._monitoring_allowed(text,inet,integer)"
        connection.exec_driver_sql(f"ALTER FUNCTION {fn} OWNER TO {net}")
        connection.exec_driver_sql(f"REVOKE ALL ON FUNCTION {fn} FROM PUBLIC")
        connection.exec_driver_sql(f"GRANT EXECUTE ON FUNCTION {fn} TO {mon}")
        for _,old,new in replacements():
            if not new.startswith("CREATE OR REPLACE"):
                new = new.replace("CREATE FUNCTION","CREATE OR REPLACE FUNCTION",1)
            connection.connection.driver_connection.execute(new)
        if reconcile_egress is not None:
            current_scope = connection.execute(text("""
                SELECT policy->'$monitoring_scope'->:ns FROM network_control.control WHERE id=1 FOR UPDATE
            """), {'ns': namespace}).scalar_one()
        connection.execute(text("""UPDATE network_control.control SET policy=jsonb_set(policy,ARRAY['$monitoring_scope'],
            COALESCE(policy->'$monitoring_scope','{}'::jsonb)||jsonb_build_object(CAST(:ns AS text),CAST(:scope AS jsonb))) WHERE id=1"""),
            {'ns':namespace,'scope':json.dumps(scope)})
        if reconcile_egress is not None:
            reconcile_egress(current_scope)
    return {"state":"CONFIRMED","namespace":namespace,"network_ports":scope}
