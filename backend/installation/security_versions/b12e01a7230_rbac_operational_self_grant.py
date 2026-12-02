"""Allow active security admins to grant themselves existing operational roles."""

from pathlib import Path

from alembic import op
from sqlalchemy import text

from installation import STANDARD_ATTR, require
from installation.rbac_contract import RBAC_SELF_GRANT_REVISION
from installation.runner import StandardScope

revision = RBAC_SELF_GRANT_REVISION
down_revision = 'b12d01a7230'
branch_labels = None
depends_on = None


def upgrade():
    scope = op.get_context().config.attributes.get(STANDARD_ATTR)
    require(type(scope) is StandardScope, 'STANDARD_CONTEXT_REQUIRED')
    connection = op.get_bind()
    scope.require('security', connection)
    sql = Path(__file__).parents[1] / 'sql/sec_rbac_operational_self_grant.sql'
    connection.execute(text(sql.read_text()))


def downgrade():
    raise RuntimeError('No automatic RBAC downgrade; preserve authority and audit')
