"""Apply one confirmed Monitoring endpoint through the STAGING Unix socket."""

import fcntl
import json
from ipaddress import IPv4Address
from pathlib import Path
import pwd
import socket
import subprocess
import sys
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from app.monitoring.api import scope_restriction
from app.monitoring.targets import load_targets
from installation import Refused, require
from installation.staging import LOCK, admin_connection, control, final_revision, load, reconcile_monitoring_egress


SOCKET_PATH = Path('/run/livenet-staging-monitoring-scope.sock')
ERRORS = {
    'STAGING_MONITORING_EGRESS_DIVERGED': 'monitoring_scope_firewall_diverged',
    'DEV_EGRESS_DIVERGED': 'monitoring_scope_firewall_diverged',
    'NFT_FAILED': 'monitoring_scope_firewall_failed',
    'MON_TARGET_OUTSIDE_SCOPE': 'target_outside_scope',
    'MON_TARGET_AUTHORIZATION_PAUSED': 'target_authorization_paused',
    'MON_INVALID_TARGET': 'invalid_target',
    'MON_IDENTIFIER_CLOSING': 'identifier_closed',
    'MON_FORBIDDEN': 'forbidden',
}


def request_port_scope(**endpoint):
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as connection:
            connection.settimeout(16)
            connection.connect(str(SOCKET_PATH))
            connection.sendall(json.dumps(endpoint).encode('ascii') + b'\n')
            with connection.makefile('rb') as reply:
                payload = json.loads(reply.readline(257))
    except OSError:
        return 'monitoring_scope_apply_unavailable'
    except ValueError:
        return 'monitoring_scope_apply_failed'
    if payload == {'status': 'applied'}:
        return None
    if isinstance(payload, dict) and payload.get('error') in (*ERRORS.values(), 'monitoring_scope_apply_failed'):
        return payload['error']
    return 'monitoring_scope_apply_failed'


def apply_port_scope(settings, targets, uid, endpoint):
    require(settings.values['environment'] == 'STAGING', 'STAGING_ONLY')
    require(set(endpoint) == {'actor', 'resource', 'identifier', 'namespace', 'ipv4', 'port'},
            'MON_INVALID_TARGET')
    actor, resource, identifier = (UUID(endpoint[name]) for name in ('actor', 'resource', 'identifier'))
    namespace, address, port = endpoint['namespace'], str(IPv4Address(endpoint['ipv4'])), endpoint['port']
    require(namespace == 'staging' and address == endpoint['ipv4'] and type(port) is int and 1 <= port <= 65535,
            'MON_INVALID_TARGET')

    with admin_connection(settings) as connection, connection.begin():
        connection.execute(text("SET LOCAL lock_timeout='3s'"))
        connection.execute(text("SET LOCAL statement_timeout='5s'"))
        final_revision(connection)
        for role in ('security_admin', 'monitoring_editor', 'monitoring_operator'):
            connection.execute(text('SELECT network_control._authorize(:actor,:role)'), dict(actor=actor, role=role))
        target = connection.execute(text("""
            SELECT i.resource_id, i.namespace, i.normalized_value, i.identifier_type,
                r.administrative_state, r.archived_at
            FROM network_control._active_identifier(:identifier) i
            JOIN inventory.resources r ON r.id=i.resource_id
        """), {'identifier': identifier}).one()
        require((target.resource_id, target.namespace, target.normalized_value) == (resource, namespace, address)
                and target.identifier_type in ('ipv4', 'IPv4') and target.administrative_state == 'active'
                and target.archived_at is None, 'MON_INVALID_TARGET')

        connection.execute(text(LOCK))
        state = control(connection, settings)
        require(not state.paused, 'MON_TARGET_AUTHORIZATION_PAUSED')
        current = state.policy.get('$monitoring_scope', {}).get(namespace)
        require(isinstance(current, dict) and current, 'MON_TARGET_OUTSIDE_SCOPE')
        restriction = scope_restriction(None, address, port, current)
        require(restriction in (None, 'port'), 'MON_TARGET_OUTSIDE_SCOPE')
        scope = current
        if restriction == 'port':
            key = f'{address}/32'
            scope = {**current, key: sorted({*current.get(key, ()), port})}
            connection.execute(text("""
                UPDATE network_control.control SET policy=jsonb_set(
                    policy, ARRAY['$monitoring_scope', :namespace], CAST(:scope AS jsonb)) WHERE id=1
            """), dict(namespace=namespace, scope=json.dumps(scope)))
            connection.execute(text("""
                SELECT network_control._audit('monitoring.scope.port_authorized', :actor, :resource,
                    jsonb_build_object('namespace', CAST(:namespace AS text), 'ipv4', CAST(:address AS text),
                        'port', CAST(:port AS integer)))
            """), dict(actor=actor, resource=resource, namespace=namespace, address=address, port=port))

        # Confirm nftables before the SQL commit. A retry can reconcile a table
        # already carrying this exact candidate after an interrupted commit.
        reconcile_monitoring_egress(uid, settings.values['database'], targets, current, scope)


def main():
    try:
        line = sys.stdin.buffer.readline(1025)
        require(len(line) <= 1024 and line.endswith(b'\n'), 'MON_INVALID_TARGET')
        endpoint = json.loads(line)
        require(isinstance(endpoint, dict), 'MON_INVALID_TARGET')
        with open('/run/lock/livenet-staging-deploy.lock', 'a', encoding='ascii') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            settings = load('/etc/livenet-staging/private/installation.json')
            targets = load_targets('/etc/livenet-staging/targets.json')
            uid = pwd.getpwnam('livenet-monitor-staging').pw_uid
            apply_port_scope(settings, targets, uid, endpoint)
        reply = {'status': 'applied'}
    except Refused as failure:
        reply = {'error': ERRORS.get(str(failure), 'monitoring_scope_apply_failed')}
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired):
        reply = {'error': ERRORS['NFT_FAILED']}
    except DBAPIError as failure:
        code = getattr(getattr(failure.orig, 'diag', None), 'message_primary', '')
        reply = {'error': ERRORS.get(code, 'monitoring_scope_apply_failed')}
    except Exception:
        reply = {'error': 'monitoring_scope_apply_failed'}
    print(json.dumps(reply), flush=True)


if __name__ == '__main__':
    main()
