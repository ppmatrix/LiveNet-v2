"""Install the optional exact target authorization profile on the pinned database."""
from pathlib import Path

from sqlalchemy import text

from installation import require
from installation.monitoring_storage import OWNERS, WORKER, storage_revisions
from installation.rbac_contract import SECURITY_REVISIONS
from installation.runner import Journal, locked, runtime_privileges

READ = "network_control.monitoring_target(uuid,uuid,text,inet,integer)"
AUTHORIZE = "network_control.authorize_monitoring_target(uuid,uuid,uuid,text,inet,integer)"
CLAIM = "monitoring.portal_pilot_claim(uuid,uuid,uuid,uuid,text,inet,integer)"
PILOT = "monitoring.pilot_claim(uuid,uuid,uuid,uuid,text,inet,integer)"


def install_monitoring_portal(settings):
    require(not Journal(settings).marker.exists(), "RECONCILE_PREVIOUS_OPERATION_FIRST")
    with locked(settings, "admin") as (connection, _), connection.begin():
        revisions = storage_revisions(connection)
        require(revisions["application"] == "d003a01a7230" and revisions["security"] in SECURITY_REVISIONS,
                "MONITORING_PORTAL_WRONG_REVISION")
        runtime_privileges(connection, settings)
        require(connection.execute(text("SELECT NOT (policy ? '$monitoring_scope') FROM network_control.control WHERE id=1"))
                .scalar_one(), "MONITORING_PORTAL_ALREADY_HAS_SCOPED_POLICY")
        connection.execute(text("SELECT pg_advisory_xact_lock(701030115)"))
        require(connection.execute(text("SELECT to_regprocedure(:pilot) IS NOT NULL"),
                                   {"pilot": PILOT}).scalar_one(), "MONITORING_PORTAL_REQUIRES_PILOT")
        quote = connection.dialect.identifier_preparer.quote
        mon, net = map(quote, OWNERS)
        runtime, worker = quote(settings.values["roles"]["runtime"]), quote(WORKER)
        source = Path(__file__).parent / "sql" / "monitoring_portal_targets.sql"
        connection.connection.driver_connection.execute(source.read_text())
        connection.exec_driver_sql(f"GRANT UPDATE(policy) ON network_control.control TO {net}")
        # The wrapper executes as the existing Monitoring functions owner.
        for signature in (READ, AUTHORIZE, CLAIM):
            owner = mon if signature == CLAIM else net
            connection.exec_driver_sql(f"ALTER FUNCTION {signature} OWNER TO {owner}")
            connection.exec_driver_sql(f"REVOKE ALL ON FUNCTION {signature} FROM PUBLIC")
        connection.exec_driver_sql(f"GRANT EXECUTE ON FUNCTION {READ} TO {runtime},{worker},{mon}")
        connection.exec_driver_sql(f"GRANT EXECUTE ON FUNCTION {AUTHORIZE} TO {runtime}")
        connection.exec_driver_sql(f"GRANT EXECUTE ON FUNCTION {CLAIM} TO {worker}")
    return {"state": "CONFIRMED"}
