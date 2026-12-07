"""Explicit STAGING installation phases and systemd pre-start checks."""

import argparse
from ipaddress import IPv4Address, IPv4Network
import json
from pathlib import Path
import pwd
import ssl
import subprocess
from urllib.parse import urlsplit
from urllib.request import HTTPSHandler, ProxyHandler, build_opener
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.exc import OperationalError

from app.dedicated import _secret
from app.discovery.policy import Policy
from app.monitoring.api import target_allowed
from app.monitoring.targets import load_targets
from installation import Refused, require
from installation.admin import grants, provision, scram
from installation.config import Settings
from installation.dev_boot import admin_connection, check_egress, nft, recover_idle, wait_for
from installation.monitoring import MonitorSettings
from installation.monitoring_scope import install_scope, parse_scope, scope_allows
from installation.monitoring_storage import (
    WORKER, configure_storage_privileges, migrate_storage, prepare_storage, storage_revisions,
)
from installation.network_runtime import MAX_STANDARD_DISCOVERY_CONCURRENCY, NetworkSettings
from installation.rbac_contract import RBAC_SELF_GRANT_REVISION
from installation.rbac_upgrade import upgrade_administration
from installation.runner import locked, migrate

EGRESS = 'livenet_monitoring_staging_egress'
INGRESS = 'livenet_staging_ingress'
FINAL = dict(application='d003a01a7230', security=RBAC_SELF_GRANT_REVISION)
LOCK = 'SELECT pg_advisory_xact_lock(701030115)'


def load(config):
    settings = Settings.load(config)
    require(settings.values['environment'] == 'STAGING', 'STAGING_ONLY')
    require(settings.values['database']['system_identifier'] is not None, 'STAGING_SID_REQUIRED')
    return settings


def web_settings(settings, path):
    web = load(path)
    for key in ('database', 'roles', 'https'):
        require(web.values[key] == settings.values[key], 'STAGING_WEB_BINDING')
    https = web.values['https']
    address = IPv4Address(https['bind'])
    origin = urlsplit(https['origin'])
    require((address.is_private or address.is_loopback)
            and not (address.is_unspecified or address.is_multicast or address.is_link_local)
            and origin.scheme == 'https' and (origin.port or 443) == https['port'],
            'STAGING_WEB_BINDING')
    return web


def read_config(path):
    def unique(pairs):
        values = dict(pairs)
        require(len(values) == len(pairs), 'STAGING_DUPLICATE_KEY')
        return values
    return json.loads(Path(path).read_text(), object_pairs_hook=unique)


def network_policy(network, discovery):
    binding = NetworkSettings.from_mapping(read_config(network))
    if binding.mode == 'blocked':
        return binding, None
    policy = Policy.from_mapping(read_config(discovery))
    require(policy.network_namespace == binding.namespace
            and policy.concurrency <= MAX_STANDARD_DISCOVERY_CONCURRENCY, 'STAGING_DISCOVERY_BINDING')
    return binding, dict(networks=[str(net) for net in policy.networks], ports=list(policy.ports))


def final_revision(connection):
    require(storage_revisions(connection) == FINAL, 'STAGING_REVISIONS')


def control(connection, settings):
    row = connection.execute(text("""SELECT paused,policy,runtime_role,admin_role,worker_role
                                     FROM network_control.control WHERE id=1""")).one()
    roles = settings.values['roles']
    require((row.runtime_role,row.admin_role,row.worker_role) == (roles['runtime'],roles['admin'],WORKER),
            'STAGING_CONTROL_IDENTITIES')
    return row


def require_idle(connection):
    require(connection.execute(text("""SELECT NOT EXISTS (
        SELECT FROM network_control.instances WHERE status<>'closed') AND NOT EXISTS (
        SELECT FROM network_control.operations WHERE status IN ('reserved','in_flight','uncertain')) AND NOT EXISTS (
        SELECT FROM discovery.jobs WHERE status IN ('queued','running','cancelling'))""")).scalar_one(),
        'STAGING_NETWORK_NOT_IDLE')


def install_worker_profile(settings, password_file):
    # The original restricted claim profile is installed as one transaction.
    verifier = scram(_secret(password_file))
    require("'" not in verifier, 'INVALID_SCRAM')
    source = (Path(__file__).parent / 'sql/monitoring_pilot.sql').read_text()
    statement = source.split('BEGIN;', 1)[1].rsplit('COMMIT;', 1)[0]
    with locked(settings, 'admin') as (connection, _), connection.begin():
        final_revision(connection)
        connection.execute(text(LOCK))
        require_idle(connection)
        require(control(connection,settings).paused, 'STAGING_NETWORK_NOT_PAUSED')
        for setting in ("log_statement='none'", "log_min_error_statement='panic'",
                        'log_parameter_max_length=0', 'log_parameter_max_length_on_error=0'):
            connection.exec_driver_sql('SET LOCAL '+setting)
        connection.connection.driver_connection.execute(statement)
        role = connection.dialect.identifier_preparer.quote(WORKER)
        database = connection.dialect.identifier_preparer.quote(settings.values['database']['name'])
        connection.exec_driver_sql(f'GRANT CONNECT ON DATABASE {database} TO {role}')
        connection.exec_driver_sql(f"ALTER ROLE {role} LOGIN PASSWORD '{verifier}' CONNECTION LIMIT 4")


def enable_network(settings, binding, policy):
    require(binding.mode == 'controlled' and policy is not None, 'STAGING_CONTROLLED_REQUIRED')
    with locked(settings, 'admin') as (connection, _), connection.begin():
        final_revision(connection)
        connection.execute(text(LOCK))
        require_idle(connection)
        require(control(connection,settings).paused, 'STAGING_NETWORK_NOT_PAUSED')
        require(connection.execute(text("""SELECT to_regprocedure('monitoring.pilot_ready(uuid)') IS NOT NULL
            AND NOT has_function_privilege('livenet_monitoring_worker',
                 'monitoring.claim_occurrence(uuid,uuid,uuid,uuid)','EXECUTE')""")).scalar_one(),
            'STAGING_WORKER_PROFILE_REQUIRED')
        row = connection.execute(text("""UPDATE network_control.control SET paused=false, policy=CAST(:policy AS jsonb)
            WHERE id=1 AND paused RETURNING id"""), {'policy':json.dumps({binding.namespace:policy})}).scalar_one_or_none()
        require(row == 1, 'STAGING_NETWORK_NOT_PAUSED')


def egress_reference(uid, database, targets, scope=None):
    require(type(uid) is int and uid > 0, 'STAGING_WORKER_UID')
    db, port = str(IPv4Address(database['host'])), database['port']
    if scope is None:
        checks = {(ip, port) for _, ip, port in targets.values()}
    else:
        def destination(network):
            cidr = IPv4Network(network)
            return str(cidr.network_address) if cidr.prefixlen == 32 else str(cidr)
        checks = {(destination(network), port) for network, ports in scope.items() for port in ports}
    endpoints = sorted({(db, port)} | checks)
    rules = ''.join(f'\t\tip daddr {ip} tcp dport {port} ct direction original '
                    f'ct original ip daddr {ip} ct original proto-dst {port} counter accept\n'
                    for ip, port in endpoints)
    return (f'table inet {EGRESS} {{\n\tchain output {{\n'
            '\t\ttype filter hook output priority filter - 10; policy accept;\n'
            f'\t\tmeta skuid {uid} counter jump worker\n\t}}\n\n\tchain worker {{\n'
            f'{rules}\t\tcounter drop\n\t}}\n}}')


def ingress_reference(https, cidrs):
    address = IPv4Address(https['bind'])
    networks = sorted({IPv4Network(item, strict=True) for item in cidrs})
    allowed = tuple(IPv4Network(net) for net in ('10.0.0.0/8','172.16.0.0/12','192.168.0.0/16','127.0.0.0/8'))
    require(networks and all(any(net.subnet_of(parent) for parent in allowed) for net in networks),
            'STAGING_LAN_CIDRS')
    sources = (net.network_address if net.prefixlen == 32 else net for net in networks)
    rules = ''.join(f'\t\tip saddr {net} ip daddr {address} tcp dport {https["port"]} counter accept\n'
                    for net in sources)
    return ('table inet livenet_staging_ingress {\n\tchain input {\n'
            '\t\ttype filter hook input priority filter - 10; policy accept;\n'
            f'{rules}\t\tip daddr {address} tcp dport {https["port"]} counter drop\n\t}}\n}}')


def web_preflight(settings, web, binding, policy):
    def probe():
        with admin_connection(settings) as connection, connection.begin():
            final_revision(connection)
            row = control(connection, settings)
            expected = binding.mode == 'blocked'
            require(row.paused == expected and (expected or row.policy.get(binding.namespace) == policy),
                    'STAGING_NETWORK_POLICY_DIVERGED')
        return True
    wait_for(probe, 'STAGING_POSTGRES_NOT_READY', transient=(OperationalError,))
    journal = Path(web.values['state_dir']) / 'discovery'
    require(not any(path.is_symlink() for path in (journal,*journal.parents)) and all(not (journal / marker).exists()
            and not (journal / marker).is_symlink() for marker in ('attempt.json','recovery.json')),
            'STAGING_DISCOVERY_JOURNAL_REQUIRES_RECOVERY')
    recover_idle(settings, binding, 'discovery', journal_checked=True)


def readiness(settings, binding, pid, ca):
    origin = settings.values['https']['origin']
    boot = UUID(Path('/proc/sys/kernel/random/boot_id').read_text().strip())
    opener = build_opener(ProxyHandler({}), HTTPSHandler(context=ssl.create_default_context(cafile=ca)))

    def probe():
        with opener.open(origin+'/api/v1/health', timeout=2) as response:
            if response.status != 200 or json.load(response).get('status') != 'ok':
                return False
        with admin_connection(settings) as connection, connection.begin():
            final_revision(connection)
            children = Path(f'/proc/{pid}/task/{pid}/children').read_text().split()
            if len(children) != 1:
                return False
            if binding.mode == 'blocked':
                return control(connection, settings).paused
            return connection.execute(text("""SELECT monitoring.pilot_ready(:host) AND EXISTS (
                 SELECT FROM network_control.instances WHERE domain='discovery' AND status='ready'
                 AND host_id=:host AND os_pid=:worker AND boot_id=:boot)
            """), dict(host=binding.host_id, worker=int(children[0]), boot=boot)).scalar_one() is True
    require(pid > 0, 'STAGING_MAINPID_REQUIRED')
    wait_for(probe, 'STAGING_WEB_NOT_READY', transient=(OSError, OperationalError))


def worker_preflight(settings, binding, policy, args):
    raw = read_config(args.worker_config)
    require(raw.pop('allowed_checks_file', None) == args.targets_file, 'STAGING_SHARED_TARGETS')
    worker = MonitorSettings.from_json(json.dumps(raw), args.worker_config)
    require(worker.values['environment'] == 'STAGING' and worker.values['database'] == settings.values['database']
            and UUID(worker.values['host_id']) == binding.host_id and binding.mode == 'controlled',
            'STAGING_WORKER_BINDING')
    targets = load_targets(args.targets_file)
    with admin_connection(settings) as connection, connection.begin():
        final_revision(connection)
        row = control(connection, settings)
        require(not row.paused and row.policy.get(binding.namespace) == policy
                and all(ns == binding.namespace and target_allowed(policy, ip, port)
                        for ns, ip, port in targets.values()), 'STAGING_MONITORING_POLICY')
        scope = row.policy.get('$monitoring_scope',{}).get(binding.namespace)
        if scope is not None:
            require(all(scope_allows(scope,ip,port) for _,ip,port in targets.values()),
                    'STAGING_MONITORING_SCOPE_LEGACY_TARGET')
        require(connection.execute(text('SELECT monitoring.pilot_ready(:host)'),
                                   {'host':binding.host_id}).scalar_one(), 'STAGING_DISCOVERY_NOT_READY')
    recover_idle(settings, binding, 'monitoring')
    expected = egress_reference(pwd.getpwnam(args.worker_user).pw_uid, worker.values['database'], targets, scope)
    check_egress(expected, EGRESS, restore=True)


def reconcile_monitoring_egress(uid, database, targets, current_scope, scope):
    baseline = egress_reference(uid, database, targets, current_scope)
    expected = egress_reference(uid, database, targets, scope)
    actual = nft('-s', 'list', 'table', 'inet', EGRESS).strip()
    require(actual in (baseline, expected), 'STAGING_MONITORING_EGRESS_DIVERGED')
    if actual != expected:
        transaction = f'delete table inet {EGRESS}\n{expected}\n'
        nft('--check', '-f', '-', source=transaction)
        require(nft('-s', 'list', 'table', 'inet', EGRESS).strip() == actual,
                'STAGING_MONITORING_EGRESS_DIVERGED')
        nft('-f', '-', source=transaction)
    check_egress(expected, EGRESS)


def configure_monitoring_scope(settings, binding, args):
    require(binding.mode == 'controlled' and binding.namespace == 'staging', 'STAGING_CONTROLLED_REQUIRED')
    state = subprocess.run(
        ['/usr/bin/systemctl','show','livenet-staging-monitoring.service',
         '-p','MainPID','-p','ControlPID','-p','ActiveState'],
        check=True,capture_output=True,text=True,timeout=5,
    ).stdout.splitlines()
    require('MainPID=0' in state and 'ControlPID=0' in state and 'ActiveState=inactive' in state,
            'STAGING_MONITORING_SCOPE_REQUIRES_STOPPED_WORKER')
    targets = load_targets(args.targets_file)
    scope = parse_scope(args.allow)
    database = settings.values['database']
    uid = pwd.getpwnam(args.worker_user).pw_uid
    def reconcile_egress(current_scope):
        reconcile_monitoring_egress(uid, database, targets, current_scope, scope)

    # Reconcile the worker's firewall before committing the controller scope.
    # After an interrupted commit, the same request can adopt the candidate table.
    result = install_scope(settings, binding.namespace, scope, targets, reconcile_egress=reconcile_egress)
    print(json.dumps(result),flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--config', required=True)
    parser.add_argument('--web-config')
    parser.add_argument('--network-config')
    parser.add_argument('--discovery-config')
    parser.add_argument('--targets-file')
    parser.add_argument('--worker-config')
    parser.add_argument('--worker-user', default='livenet-monitor-staging')
    parser.add_argument('--password-file')
    parser.add_argument('--https-ca')
    parser.add_argument('--lan-cidr', action='append', default=[])
    parser.add_argument('--pid', type=int)
    parser.add_argument('--allow',action='append',default=[])
    phases = dict(provision=provision, migrate=lambda s: migrate(s, expected_application='base', expected_security='base'),
                  grants=grants, **{'prepare-storage':prepare_storage,'migrate-storage':migrate_storage,
                  'storage-grants':configure_storage_privileges,'rbac-administration':upgrade_administration})
    parser.add_argument('action', choices=(*phases, 'worker-profile', 'enable-network', 'prepare-web',
                                           'web-ready', 'prepare-monitoring', 'install-monitoring-scope'))
    args = parser.parse_args()
    try:
        settings = load(args.config)
        if args.action in phases:
            result = phases[args.action](settings)
            if result is not None:
                print(json.dumps(result))
        elif args.action == 'worker-profile':
            install_worker_profile(settings, args.password_file)
        else:
            binding, policy = network_policy(args.network_config, args.discovery_config)
            if args.action == 'enable-network':
                enable_network(settings, binding, policy)
            elif args.action == 'install-monitoring-scope':
                configure_monitoring_scope(settings,binding,args)
            elif args.action == 'prepare-monitoring':
                worker_preflight(settings, binding, policy, args)
            else:
                web = web_settings(settings, args.web_config)
                if args.action == 'prepare-web':
                    web_preflight(settings, web, binding, policy)
                    check_egress(ingress_reference(web.values['https'], args.lan_cidr), INGRESS, restore=True)
                else:
                    readiness(settings, binding, args.pid, args.https_ca)
    except Refused as error:
        print(str(error), flush=True)
        return 78
    except Exception as error:
        print('STAGING_UNCONFIRMED: '+type(error).__name__, flush=True)
        return 78
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
