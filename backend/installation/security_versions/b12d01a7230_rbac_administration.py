"""Opt-in SEC-RBAC-01 API functions and one explicit non-inheriting admin role."""
from pathlib import Path
from alembic import op
from sqlalchemy import text
from installation import STANDARD_ATTR,require
from installation.runner import StandardScope

revision='b12d01a7230'
down_revision='b12c01a7230'
branch_labels=None
depends_on=None


def upgrade():
    scope=op.get_context().config.attributes.get(STANDARD_ATTR)
    require(type(scope) is StandardScope,'STANDARD_CONTEXT_REQUIRED')
    c=op.get_bind();scope.require('security',c)
    require(scope.chain=='security','WRONG_CHAIN')
    op.drop_constraint('ck_global_role_grants_role','global_role_grants',schema='security',type_='check')
    op.create_check_constraint('ck_global_role_grants_role','global_role_grants',"role IN ('inventory_reader','inventory_editor','monitoring_reader','monitoring_editor','monitoring_operator','security_admin')",schema='security')
    c.execute(text((Path(__file__).parents[1]/'sql/sec_rbac_01_v1.sql').read_text()))
    # Existing migrator owns these bounded definers, as it owns security tables.
    # Runtime never acquires INSERT/DELETE/UPDATE on role grants or users.
    runtime=c.dialect.identifier_preparer.quote(scope.settings.values['roles']['runtime'])
    for signature in ('security.read_user_roles(uuid,uuid)','security.change_user_role(uuid,uuid,text,text,text)'):
        c.exec_driver_sql('GRANT EXECUTE ON FUNCTION '+signature+' TO '+runtime)


def downgrade():
    raise RuntimeError('No automatic RBAC downgrade; preserve authority and audit')
