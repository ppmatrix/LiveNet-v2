"""Apply the opt-in DEV security policy revision to an existing RBAC installation."""

import argparse
import json
import os
from pathlib import Path

from alembic import command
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


def upgrade(settings):
    require(settings.values['environment'] == 'DEV', 'RBAC_UPGRADE_DEV_ONLY')
    config = migration_config()
    with locked(settings, 'migrator') as (connection, _):
        with connection.begin() as transaction:
            require(storage_revisions(connection) == BEFORE, 'RBAC_UPGRADE_WRONG_SOURCE')
            scope = StandardScope(connection, transaction, settings, 'security')
            config.attributes.update(connection=connection, standard_chain='security')
            config.attributes[STANDARD_ATTR] = scope
            command.upgrade(config, RBAC_SELF_GRANT_REVISION)
            scope.assert_bound(connection)
            require(storage_revisions(connection) == AFTER, 'RBAC_UPGRADE_WRONG_RESULT')
        with settings.connect('migrator') as fresh:
            identity(fresh, settings, 'migrator')
            require(storage_revisions(fresh) == AFTER, 'RBAC_UPGRADE_UNCONFIRMED')
    return dict(state='CONFIRMED', revisions=AFTER)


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
