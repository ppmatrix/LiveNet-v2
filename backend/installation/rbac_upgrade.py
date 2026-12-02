"""Apply the opt-in DEV security policy revision to an existing RBAC installation."""

import argparse
import json
import os
from pathlib import Path

from alembic import command
from sqlalchemy import text
from alembic.script import ScriptDirectory

from installation import Refused, STANDARD_ATTR, require
from installation.config import Settings
from installation.monitoring_storage import storage_revisions
from installation.rbac_contract import RBAC_SELF_GRANT_REVISION
from installation.runner import StandardScope, identity, locked, script_config

BEFORE = dict(application='d003a01a7230', security='b12d01a7230')
AFTER = dict(BEFORE, security=RBAC_SELF_GRANT_REVISION)


def migration_config():
    config = script_config('security')
    installation = Path(__file__).resolve().parent
    config.set_main_option('version_locations', os.pathsep.join(
        (config.get_main_option('version_locations'), str(installation / 'security_versions'))))
    for filename in ('sec_rbac_01_v1.sql', 'sec_rbac_operational_self_grant.sql'):
        require((installation / 'sql' / filename).is_file(), 'RBAC_UPGRADE_MISSING_SQL_ASSET')
    graph = ScriptDirectory.from_config(config)
    revisions = tuple(row.revision for row in graph.walk_revisions(head=RBAC_SELF_GRANT_REVISION))
    require(revisions == (RBAC_SELF_GRANT_REVISION, BEFORE['security'], 'b12c01a7230', 'b12b01a7230'),
            'RBAC_UPGRADE_INCOMPLETE_CHAIN')
    return config


def _upgrade(settings, before, after):
    config = migration_config()
    with locked(settings, 'migrator') as (connection, _):
        with connection.begin() as transaction:
            require(storage_revisions(connection) == before, 'RBAC_UPGRADE_WRONG_SOURCE')
            if settings.values['environment'] == 'STAGING' and after == AFTER:
                require(connection.execute(text("""SELECT EXISTS (
                   SELECT FROM security.local_users u
                   JOIN security.global_role_grants g ON g.user_id=u.id
                   JOIN audit.events e ON e.action='security.admin_bootstrap.completed'
                      AND e.changes->>'user_id'=u.id::text
                   WHERE u.login='security-admin' AND u.status='active'
                      AND g.role='security_admin' AND g.scope_type='global' AND g.scope_id IS NULL
                )""")).scalar_one() is True, 'RBAC_FIRST_ADMIN_REQUIRED')
            scope = StandardScope(connection, transaction, settings, 'security')
            config.attributes.update(connection=connection, standard_chain='security')
            config.attributes[STANDARD_ATTR] = scope
            command.upgrade(config, after['security'])
            scope.assert_bound(connection)
            require(storage_revisions(connection) == after, 'RBAC_UPGRADE_WRONG_RESULT')
        with settings.connect('migrator') as fresh:
            identity(fresh, settings, 'migrator')
            require(storage_revisions(fresh) == after, 'RBAC_UPGRADE_UNCONFIRMED')
    return dict(state='CONFIRMED', revisions=after)


def upgrade_administration(settings):
    require(settings.values['environment'] == 'STAGING', 'RBAC_PREPARE_STAGING_ONLY')
    return _upgrade(settings, dict(BEFORE, security='b12c01a7230'), BEFORE)


def upgrade(settings):
    require(settings.values['environment'] in {'DEV','STAGING'}, 'RBAC_UPGRADE_ENVIRONMENT')
    return _upgrade(settings, BEFORE, AFTER)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument('--config')
    mode.add_argument('--check-package', action='store_true', help='Load the migration chain without PostgreSQL')
    args = parser.parse_args()
    try:
        if args.check_package:
            migration_config()
            print(json.dumps({'state': 'PACKAGE_OK', 'security': RBAC_SELF_GRANT_REVISION}))
        else:
            print(json.dumps(upgrade(Settings.load(args.config)), sort_keys=True))
    except Refused as error:
        print(str(error))
        return 78
    except Exception as error:
        print('RBAC_UPGRADE_REFUSED_OR_UNCERTAIN: ' + type(error).__name__)
        return 78
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
