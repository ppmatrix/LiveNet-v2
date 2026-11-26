"""Explicit global roles, with no automatic inheritance or bootstrap."""
from app.monitoring.roles import MONITORING_ROLES

ADMIN_ROLE='security_admin'
ROLES=frozenset({'inventory_reader','inventory_editor',*MONITORING_ROLES,ADMIN_ROLE})
