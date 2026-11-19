"""Opt-in MON-DISP-01 storage only; standard installation target stays d002."""
from pathlib import Path
from alembic import op
from sqlalchemy import text
from installation import STANDARD_ATTR,require
from installation.runner import StandardScope

revision='d003a01a7230'
down_revision='d002a01a7230'
branch_labels=None
depends_on=None


def upgrade():
    scope=op.get_context().config.attributes.get(STANDARD_ATTR)
    require(type(scope) is StandardScope,'STANDARD_CONTEXT_REQUIRED')
    scope.require('inventory',op.get_bind())
    require(scope.chain=='application','WRONG_CHAIN')
    connection=op.get_bind()
    for schema in ('monitoring','network_control'):
        require(connection.execute(text("SELECT nspowner=(SELECT oid FROM pg_roles WHERE rolname=current_user) FROM pg_namespace WHERE nspname=:s"),dict(s=schema)).scalar_one_or_none() is True,'MON_ADMIN_PREPARE_SCHEMA')
    op.create_unique_constraint('uq_identifier_resource_binding','resource_identifiers',['id','resource_id'],schema='inventory')
    # Frozen versioned SQL, independent of later changes to ORM metadata.
    directory=Path(__file__).parents[1]/'sql'
    for name in ('mon_disp_01_v1_schema.sql','mon_disp_01_v1_functions.sql'):
        connection.execute(text((directory/name).read_text()))
    connection.execute(text("INSERT INTO network_control.control(id,paused,runtime_role,worker_role,admin_role,policy) VALUES(1,true,:r,'livenet_monitoring_worker',:a,'{}')"),dict(r=scope.settings.values['roles']['runtime'],a=scope.settings.values['roles']['admin']))
    connection.execute(text("INSERT INTO network_control.identifier_barriers(identifier_id,status,closed_at) SELECT id,'closed',valid_until FROM inventory.resource_identifiers WHERE valid_until IS NOT NULL"))
    functions=connection.execute(text("SELECT n.nspname,p.proname,pg_get_function_identity_arguments(p.oid) args FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace WHERE n.nspname IN ('monitoring','network_control')")).mappings()
    q=connection.dialect.identifier_preparer.quote
    for f in functions:
        connection.exec_driver_sql('REVOKE ALL ON FUNCTION '+q(f['nspname'])+'.'+q(f['proname'])+'('+f['args']+') FROM PUBLIC')


def downgrade():
    raise RuntimeError('No monitoring downgrade; preserve history and reconcile explicitly')
