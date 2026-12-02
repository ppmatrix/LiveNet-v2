"""Readiness and clean-owner recovery for the persistent progbox DEV units."""
import argparse
from contextlib import contextmanager
import json
from pathlib import Path
import ssl
import subprocess
import time
from urllib.request import HTTPSHandler, ProxyHandler, build_opener
from uuid import UUID, uuid4

from sqlalchemy import text
from sqlalchemy.exc import OperationalError

from app.network_control.recovery import LocalProcessVerifier, ProcessIdentity
from app.network_control.store import PostgresStore
from installation import Refused, require
from installation.config import Settings
from installation.discovery import journal_for
from installation.network_runtime import NetworkSettings, verify_contract
from installation.runner import identity
from installation.runtime import runtime_connection

TABLE = 'livenet_monitoring_dev_egress'
NFT = '/usr/sbin/nft'
DB = ('172.29.0.2', 5432, 'livenet_v2_dev', '7705421224394444834')
ORIGIN = 'https://localhost:8443'


def nft(*args, source=None):
    return subprocess.run((NFT, *args), input=source, capture_output=True, text=True,
                          timeout=5, check=True).stdout


def egress(path, *, restore=False):
    check_egress(Path(path).read_text(encoding='ascii'), TABLE, restore=restore)


def check_egress(expected, table, *, restore=False):
    expected = expected.strip()
    require(expected.startswith(f'table inet {table} {{\n'), 'DEV_EGRESS_REFERENCE')
    if restore:
        catalog = json.loads(nft('-j', 'list', 'tables'))['nftables']
        require(isinstance(catalog, list) and any('metainfo' in row for row in catalog),
                'DEV_EGRESS_CATALOG')
        require(all(set(row) in ({'metainfo'}, {'table'}) for row in catalog), 'DEV_EGRESS_CATALOG')
        if not any(row.get('table', {}).get('family') == 'inet'
                   and row['table'].get('name') == table for row in catalog):
            # One exclusive transaction. A concurrently created table makes it fail.
            nft('-f', '-', source=f'create table inet {table}\n{expected}\n')
    require(nft('-s', 'list', 'table', 'inet', table).strip() == expected, 'DEV_EGRESS_DIVERGED')


def load(config, network):
    settings = Settings.load(config)
    db = settings.values['database']
    https = settings.values['https']
    require(settings.values['environment'] == 'DEV'
            and (db['host'], db['port'], db['name'], db['system_identifier']) == DB
            and (https['bind'], https['port'], https['origin']) == ('127.0.0.1', 8443, ORIGIN),
            'DEV_BOOT_BINDING')
    binding = NetworkSettings.load(network)
    require(binding.mode == 'controlled', 'DEV_DISCOVERY_NOT_CONTROLLED')
    return settings, binding


def wait_for(predicate, reason, *, seconds=40, transient=()):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        try:
            if predicate():
                return
        except transient:
            pass
        time.sleep(1)
    raise Refused(reason)


def wait_database(settings):
    def probe():
        with runtime_connection(settings) as connection:
            verify_contract(settings, connection)
        return True
    wait_for(probe, 'DEV_POSTGRES_NOT_READY', transient=(OperationalError,))


@contextmanager
def admin_connection(settings):
    with settings.connect('admin') as connection:
        identity(connection, settings, 'admin')
        connection.rollback()
        yield connection


def recover_idle(settings, binding, domain, *, journal_checked=False):
    """Reconcile only dead owners without sessions, outstanding work or journal entries."""
    journal = journal_for(settings) if domain == 'discovery' and not journal_checked else None
    if journal is not None:
        journal.acquire()
    try:
        if journal is not None:
            require(not journal.read('attempt') and not journal.read('recovery'),
                    'DEV_DISCOVERY_JOURNAL_REQUIRES_RECOVERY')
        with admin_connection(settings) as c, c.begin():
            c.execute(text('SET TRANSACTION READ ONLY'))
            owners = c.execute(text("""SELECT id, host_id, boot_id, os_pid, start_ticks,
               EXISTS (SELECT FROM pg_stat_activity WHERE pid=i.backend_pid) AS session_present
               FROM network_control.instances i WHERE domain=:domain AND status<>'closed'
            """), dict(domain=domain)).all()
            if not owners:
                return
            require(len(owners) == 1 and not owners[0].session_present, 'DEV_PREVIOUS_SESSION_UNRESOLVED')
            owner = ProcessIdentity(*owners[0][:5])
            # Observe outstanding operations after proving the old database session
            # is gone. Without its backend/leader lock it cannot admit or commit more.
            require(not c.execute(text("""SELECT EXISTS (SELECT FROM network_control.operations
                WHERE instance_id=:owner AND status IN ('reserved','in_flight','uncertain'))
            """), dict(owner=owner.instance_id)).scalar_one(), 'DEV_RESERVATIONS_REQUIRE_RECOVERY')
            if domain == 'discovery':
                require(not c.execute(text("""SELECT EXISTS (SELECT FROM discovery.jobs
                    WHERE status IN ('running','cancelling'))""")).scalar_one(),
                    'DEV_DISCOVERY_JOBS_REQUIRE_RECOVERY')
        verifier = LocalProcessVerifier(binding.host_id)
        PostgresStore(lambda: settings.connect('admin')).recover(uuid4(), owner, verifier)
    finally:
        if journal is not None:
            journal.release()


def web_ready(settings, binding, pid):
    require(pid > 0, 'DEV_WEB_MAINPID_UNAVAILABLE')
    boot = UUID(Path('/proc/sys/kernel/random/boot_id').read_text().strip())
    tls = ssl.create_default_context(cafile=settings.values['https']['certificate'])
    opener = build_opener(ProxyHandler({}), HTTPSHandler(context=tls))

    def probe():
        with opener.open(ORIGIN + '/api/v1/health', timeout=2) as response:
            if response.status != 200 or json.load(response).get('status') != 'ok':
                return False
        with admin_connection(settings) as c, c.begin():
            c.execute(text('SET TRANSACTION READ ONLY'))
            return c.execute(text("""SELECT monitoring.pilot_ready(:host) AND EXISTS (
                SELECT FROM network_control.instances
                WHERE domain='discovery' AND status='ready' AND host_id=:host
                  AND os_pid=:pid AND boot_id=:boot)
            """), dict(host=binding.host_id, pid=pid, boot=boot)).scalar_one() is True

    wait_for(probe, 'DEV_DISCOVERY_NOT_READY', transient=(OSError, OperationalError))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='command', required=True)
    for name in ('restore-egress', 'verify-egress'):
        commands.add_parser(name).add_argument('reference')
    for name in ('prepare-web', 'web-ready', 'prepare-monitoring'):
        command = commands.add_parser(name)
        command.add_argument('config')
        command.add_argument('network')
        if name == 'web-ready':
            command.add_argument('pid', type=int)
    args = parser.parse_args()
    try:
        if args.command.endswith('-egress'):
            egress(args.reference, restore=args.command == 'restore-egress')
        else:
            settings, binding = load(args.config, args.network)
            if args.command == 'web-ready':
                web_ready(settings, binding, args.pid)
            else:
                if args.command == 'prepare-web':
                    wait_database(settings)
                recover_idle(settings, binding, 'discovery' if args.command == 'prepare-web' else 'monitoring')
    except Exception as error:
        print(str(error) if type(error) is Refused else 'DEV_BOOT_UNCONFIRMED: ' + type(error).__name__, flush=True)
        return 78
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
