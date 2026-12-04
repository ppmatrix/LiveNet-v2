"""Allowlisted Monitoring worker using the common SQL controller directly."""
from ipaddress import IPv4Address
import json
import signal
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from app.dedicated import _secret
from app.monitoring.targets import PRIVATE_NETWORKS, load_targets, parse_targets
from app.monitoring.worker import Scheduler
from app.network_control.controller import Endpoint
from app.network_control.store import PostgresStore
from installation import Refused, require
from installation.monitoring import MonitorSettings


def load_config(path):
    config = json.loads(_secret(path), object_pairs_hook=MonitorSettings._pairs)
    require(isinstance(config, dict) and ('allowed_checks' in config) != ('allowed_checks_file' in config),
            'MON_PILOT_CONFIG')
    shared_targets = 'allowed_checks_file' in config
    try:
        targets = (parse_targets(config.pop('allowed_checks')) if 'allowed_checks' in config
                   else load_targets(config.pop('allowed_checks_file')))
    except (OSError, ValueError) as error:
        raise Refused('MON_PILOT_TARGETS_UNAVAILABLE' if isinstance(error, OSError) else
                      'MON_PILOT_CHECKS' if str(error) == 'MON_PILOT_CHECKS' else 'MON_PILOT_CHECK') from None
    settings = MonitorSettings.from_json(json.dumps(config), path)
    environment = settings.values['environment']
    require(environment in {'DEV','STAGING'}, 'MON_PILOT_ENVIRONMENT')
    require(environment != 'STAGING' or shared_targets, 'MON_PILOT_SHARED_TARGETS_REQUIRED')
    database_address = IPv4Address(settings.values['database']['host'])
    require(any(database_address in n for n in PRIVATE_NETWORKS) or
            (environment == 'STAGING' and database_address.is_loopback), 'MON_PILOT_DATABASE_ADDRESS')
    return settings, {check: Endpoint(*target) for check, target in targets.items()}


class PilotStore(PostgresStore):
    def __init__(self, connect, endpoints, host_id):
        super().__init__(connect)
        self.endpoints = dict(endpoints)
        self.host_id = host_id
        self.portal_targets = False
        self.configured_targets = json.dumps([
            dict(id=str(check), namespace=target.namespace, ipv4=target.ipv4, port=target.port)
            for check, target in endpoints.items()
        ])

    def prepare_leader(self, connection):
        ready = connection.execute(text('SELECT monitoring.pilot_ready(:host)'), {'host': self.host_id}).scalar_one()
        require(ready is True, 'MON_PILOT_DISCOVERY_NOT_CONTROLLED')
        self.portal_targets = connection.execute(text("""SELECT COALESCE(has_function_privilege(
            to_regprocedure('monitoring.portal_pilot_claim(uuid,uuid,uuid,uuid,text,inet,integer)'),
            'EXECUTE'),false)""")).scalar_one()

    def scheduler_snapshot(self, instance):
        # Use the existing readiness and time checks. Select pilot IDs before
        # applying the limit so unrelated due checks cannot starve the pilot.
        with self._transaction(readonly=True) as c:
            self.prepare_leader(c)
            snapshot = c.execute(text('SELECT monitoring.scheduler_snapshot(:instance)'),
                                 {'instance': instance}).scalar_one()
            portal = (' OR network_control.monitoring_target(v.resource_id,v.identifier_id,v.namespace,v.target_ipv4,v.port)'
                      if self.portal_targets else '')
            checks = c.execute(text(f"""
                SELECT s.check_id FROM monitoring.schedule s
                JOIN monitoring.checks c ON c.id=s.check_id
                JOIN monitoring.check_versions v ON (v.check_id,v.revision)=(c.id,c.current_revision)
                JOIN inventory.resource_identifiers z ON z.id=v.identifier_id
                JOIN inventory.resources rsrc ON rsrc.id=c.resource_id
                WHERE c.enabled AND (EXISTS (SELECT FROM jsonb_to_recordset(CAST(:targets AS jsonb))
                     AS allowed(id uuid, namespace text, ipv4 inet, port integer)
                     WHERE (allowed.id,allowed.namespace,allowed.ipv4,allowed.port)
                       =(v.check_id,v.namespace,v.target_ipv4,v.port)){portal})
                  AND c.blocked_reason IS NULL AND s.next_due_at<=CAST(:observed AS timestamptz)
                  AND s.generation=c.authorization_generation AND z.valid_until IS NULL
                  AND z.valid_from<=CAST(:observed AS timestamptz)
                  AND rsrc.administrative_state='active' AND rsrc.archived_at IS NULL
                  AND NOT EXISTS (SELECT FROM monitoring.runs r WHERE r.check_id=s.check_id
                                  AND r.status IN ('admitted','running','uncertain'))
                ORDER BY s.next_due_at,s.check_id
            """), {'targets': self.configured_targets, 'observed': snapshot['observed_at']}).scalars()
            return dict(snapshot, checks=[str(check) for check in checks])

    def operation(self, op, instance):
        # Fresh proof on permit publication and before socket handoff. A loss
        # of Discovery must not prevent recording a confirmed physical close.
        with self._transaction(readonly=True) as c:
            row = c.execute(text("""
                SELECT network_control.inspect_operation(:op,:instance), monitoring.pilot_ready(:host)
            """), {'op': op, 'instance': instance, 'host': self.host_id}).one()
        observed, ready = row
        if observed and observed['status'] in {'reserved', 'in_flight'} and ready is not True:
            observed['authoritative'] = False
        return observed

    def write(self, phase, *, publish_admission=None, **params):
        if phase != 'T1':
            return super().write(phase, publish_admission=publish_admission, **params)
        target = self.endpoints.get(params['check'])
        if target is None and not self.portal_targets:
            return None
        function = 'portal_pilot_claim' if self.portal_targets else 'pilot_claim'
        try:
            return self._write(
                phase, f'SELECT monitoring.{function}(:run,:op,:instance,:check,:ns,CAST(:ip AS inet),:port)',
                publish_admission=publish_admission, ns=target.namespace if target else None,
                ip=target.ipv4 if target else None, port=target.port if target else None, **params,
            )
        except DBAPIError as error:
            # A check may be edited, disabled or blocked between reading the
            # schedule and T1. These explicit SQL rejections roll back T1.
            # Lost COMMIT responses and controller failures still fence the worker.
            code = getattr(getattr(error.orig, 'diag', None), 'message_primary', None)
            if publish_admission is None and getattr(error.orig, 'sqlstate', None) == 'P0001' and code in {
                'MON_PILOT_TARGET_NOT_ALLOWED', 'MON_NOT_ENABLED', 'MON_IDENTIFIER_CLOSING',
                'MON_RESOURCE_NOT_ACTIVE', 'NETWORK_NOT_ALLOWED_OR_PAUSED',
            }:
                return None
            raise


def monitor_pilot(config_file):
    settings, endpoints = load_config(config_file)
    host_id = UUID(settings.values['host_id'])
    store = PilotStore(settings.connect, endpoints, host_id)
    scheduler = Scheduler(store, host_id, prepare_leader=store.prepare_leader, poll_seconds=1)
    previous = {}

    def stop(signum, frame):
        scheduler.signal_stop()

    try:
        for sig in (signal.SIGTERM, signal.SIGINT):
            previous[sig] = signal.signal(sig, stop)
        return scheduler.run()
    finally:
        for sig, handler in previous.items():
            signal.signal(sig, handler)
