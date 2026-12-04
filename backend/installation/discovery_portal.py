"""Install the Discovery-only policy port on the existing controlled schema."""
from pathlib import Path
import re

from sqlalchemy import text

from app.discovery.policy import Policy
from installation import require
from installation.network_runtime import MAX_STANDARD_DISCOVERY_CONCURRENCY
from installation.monitoring_storage import OWNERS, storage_revisions
from installation.rbac_contract import SECURITY_REVISIONS
from installation.runner import Journal, locked, runtime_privileges

SQL = Path(__file__).parent / "sql"
CONTROLLER = {
    "reserve_operation(uuid,uuid,text,inet,integer,uuid,uuid,uuid)": (
        "_allowed(p_namespace,p_ip,p_port)", "i.domain", "_discovery_allowed(p_namespace,p_ip,p_port,p_job)",
    ),
    "start_operation(uuid,uuid)": (
        "_allowed(o.namespace,o.target_ipv4,o.port)", "o.domain",
        "_discovery_allowed(o.namespace,o.target_ipv4,o.port,o.job_id)",
    ),
    "inspect_operation(uuid,uuid)": (
        "_allowed(o.namespace,o.target_ipv4,o.port)", "o.domain",
        "_discovery_allowed(o.namespace,o.target_ipv4,o.port,o.job_id)",
    ),
}
HELPERS = ("read_discovery_policy(text)", "save_discovery_policy(uuid,text,jsonb)",
           "_discovery_allowed(text,inet,integer,uuid)")



def load_discovery_policy(connection, baseline):
    available = connection.execute(text("""SELECT COALESCE(has_function_privilege(
        to_regprocedure('network_control.save_discovery_policy(uuid,text,jsonb)'), 'EXECUTE'),false)""")).scalar_one()
    if not available:
        return baseline, False
    saved = connection.execute(text('SELECT network_control.read_discovery_policy(:ns)'),
                               {'ns': baseline.network_namespace}).scalar_one()
    if saved is None:
        return baseline, True
    policy = Policy.from_mapping(saved)
    require(policy.network_namespace == baseline.network_namespace and policy.network_ports
            and policy.concurrency <= MAX_STANDARD_DISCOVERY_CONCURRENCY, 'DISCOVERY_PORTAL_POLICY_INVALID')
    return policy, True


def install_discovery_portal(settings):
    require(not Journal(settings).marker.exists(), "RECONCILE_PREVIOUS_OPERATION_FIRST")
    original_sql = (SQL / "mon_disp_01_v1_functions.sql").read_text()
    with locked(settings, "admin") as (connection, _), connection.begin():
        revisions = storage_revisions(connection)
        require(revisions["application"] == "d003a01a7230" and revisions["security"] in SECURITY_REVISIONS,
                "DISCOVERY_POLICY_WRONG_REVISION")
        runtime_privileges(connection, settings)
        connection.execute(text("SELECT pg_advisory_xact_lock(701030112),pg_advisory_xact_lock(701030115)"))
        require(connection.execute(text("""SELECT NOT EXISTS(SELECT FROM discovery.jobs
                WHERE status IN ('queued','running','cancelling')) AND NOT EXISTS(SELECT FROM network_control.operations
                WHERE domain='discovery' AND status IN ('reserved','in_flight','uncertain'))""")).scalar_one(),
                "DISCOVERY_POLICY_BUSY")
        quote = connection.dialect.identifier_preparer.quote
        owner, runtime = quote(OWNERS[1]), quote(settings.values["roles"]["runtime"])
        connection.connection.driver_connection.execute((SQL / "discovery_portal_policy.sql").read_text())
        connection.exec_driver_sql(f"GRANT UPDATE(policy) ON network_control.control TO {owner}")
        for signature in HELPERS:
            name = "network_control." + signature
            connection.exec_driver_sql(f"ALTER FUNCTION {name} OWNER TO {owner}")
            connection.exec_driver_sql(f"REVOKE ALL ON FUNCTION {name} FROM PUBLIC")
            if not signature.startswith("_"):
                connection.exec_driver_sql(f"GRANT EXECUTE ON FUNCTION {name} TO {runtime}")
        for signature, (allowed, domain, alternate) in CONTROLLER.items():
            name = signature.split("(", 1)[0]
            original = re.search(rf"CREATE FUNCTION network_control\.{name}\(.*?\$\$;", original_sql, re.S).group()
            call = "network_control." + allowed
            branch = f"CASE WHEN {domain}='discovery' THEN network_control.{alternate} ELSE {call} END"
            require(original.count(call) == 1, "DISCOVERY_POLICY_SOURCE_CHANGED")
            revised = original.replace(call, branch).replace("CREATE FUNCTION", "CREATE OR REPLACE FUNCTION", 1)
            live = connection.execute(text("""SELECT prosrc FROM pg_proc WHERE oid=to_regprocedure(:signature)"""),
                                      {"signature": "network_control." + signature}).scalar_one_or_none()
            require(live in (original.split("$$")[1], revised.split("$$")[1]), "DISCOVERY_CONTROLLER_DIVERGES")
            with connection.connection.driver_connection.cursor() as cursor:
                cursor.execute(revised)
    return {"state": "CONFIRMED"}
