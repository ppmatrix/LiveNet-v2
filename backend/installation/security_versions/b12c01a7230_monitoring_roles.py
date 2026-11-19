"""Allow three independent Monitoring roles; no role assignments or inheritance."""
from alembic import op
from installation import STANDARD_ATTR,require
from installation.runner import StandardScope
revision='b12c01a7230'
down_revision='b12b01a7230'
branch_labels=None
depends_on=None


def upgrade():
    scope=op.get_context().config.attributes.get(STANDARD_ATTR)
    require(type(scope) is StandardScope,'STANDARD_CONTEXT_REQUIRED')
    scope.require('security',op.get_bind())
    op.drop_constraint('ck_global_role_grants_role','global_role_grants',schema='security',type_='check')
    op.create_check_constraint('ck_global_role_grants_role','global_role_grants',"role IN ('inventory_reader','inventory_editor','monitoring_reader','monitoring_editor','monitoring_operator')",schema='security')


def downgrade():
    raise RuntimeError('No automatic security downgrade; preserve role grants')
