"""Portable standard factory: real security + Inventory share configured sessions.

No account/schema creation at startup. The historical dedicated factory remains
unchanged. HTTPS origin is environment data, never a lab hostname in this core.
"""
from pathlib import Path
import os

from flask import request, send_from_directory, abort
from sqlalchemy import text
from sqlalchemy.orm import Session

from app import create_app
from app.dedicated import _secret
from app.security.policy import SecurityPolicy
from app.trusted_proxy import TrustedProxy
from installation import require
from installation.config import Settings


def runtime_connection(settings):
    conn=settings.connect('runtime')
    try:
        row=conn.execute(text("""SELECT current_database() AS database,session_user::text AS principal,current_user::text AS effective_principal,
          r.rolsuper OR r.rolcreatedb OR r.rolcreaterole OR r.rolreplication OR r.rolbypassrls AS elevated,
          EXISTS(SELECT FROM pg_catalog.pg_auth_members WHERE member=r.oid) AS memberships,
          EXISTS(SELECT FROM pg_catalog.pg_namespace n WHERE n.nspname IN ('inventory','audit','security','public','discovery')
            AND (n.nspowner=r.oid OR pg_catalog.has_schema_privilege(r.oid,n.oid,'CREATE'))) AS ddl,
          EXISTS(SELECT FROM pg_catalog.pg_shdepend WHERE refclassid='pg_catalog.pg_authid'::pg_catalog.regclass AND refobjid=r.oid AND deptype='o') AS ownership,
          d.datdba=r.oid OR pg_catalog.has_database_privilege(r.oid,d.oid,'CREATE') OR pg_catalog.has_database_privilege(r.oid,d.oid,'TEMP') AS database_power
          FROM pg_catalog.pg_roles r JOIN pg_catalog.pg_database d ON d.datname=current_database() WHERE r.rolname=current_user""")).mappings().one()
        require(row['database']==settings.values['database']['name'] and
            row['principal']==row['effective_principal']==settings.values['roles']['runtime'],'WRONG_RUNTIME_DESTINATION')
        require(all(row[key] is False for key in ('elevated','memberships','ddl','ownership','database_power')),'RUNTIME_EXCESS_PRIVILEGES')
        conn.rollback()
        return conn
    except BaseException:
        conn.close();raise


def create_standard_app(config_file, *, rollback=False, frontend_dist=None):
    settings=Settings.load(config_file)
    from installation.network_runtime import NetworkSettings,select_mode,verify_contract
    required=[False]
    def connect():
        conn=runtime_connection(settings)
        try:
            if required[0]:verify_contract(settings,conn)
            return conn
        except BaseException:
            conn.close();raise
    class RuntimeSession(Session):
        def __init__(self):
            self.owned_connection=connect()
            try:super().__init__(bind=self.owned_connection,expire_on_commit=False,autoflush=False)
            except BaseException:self.owned_connection.close();raise
        def close(self):
            try:super().close()
            finally:self.owned_connection.close()
    from app.discovery.policy import Policy
    discovery_file=None if rollback else os.environ.get('LIVENET_DISCOVERY_CONFIG')
    discovery_policy=Policy.load(discovery_file) if discovery_file else None
    network_file=None if rollback else os.environ.get('LIVENET_NETWORK_CONFIG')
    network=NetworkSettings.load(network_file) if network_file else None
    mode,required[0]=select_mode(settings,connect,discovery_policy,network,rollback=rollback)
    portal_policy = False
    if mode == 'controlled':
        from installation.discovery_portal import load_discovery_policy
        with connect() as connection, connection.begin():
            discovery_policy, portal_policy = load_discovery_policy(connection, discovery_policy)
    from installation.discovery import journal_for
    journal=journal_for(settings) if discovery_policy and mode!='blocked' else None
    controller_factory=None;closer=None;holder={}
    if required[0]:
        from app.inventory.closing import IdentifierCloser
        def controllers():
            worker=holder.get('app').extensions['discovery']['worker'] if holder.get('app') else None
            controller=getattr(worker,'network_controller',None)
            return (controller,) if controller is not None else ()
        closer=IdentifierCloser(controllers)
    if mode=='controlled':
        from app.discovery.controlled import register_discovery_controller
        from app.network_control.store import PostgresStore
        store=PostgresStore(connect)
        controller_factory=lambda connection:register_discovery_controller(connection,store,network.host_id,journal.identity)
    app=create_app('production',security_config=dict(SECURITY_ENABLED=True,
        SECURITY_HTTPS_ORIGIN=settings.values['https']['origin'],
        SECURITY_CSRF_KEY=_secret(settings.values['csrf_key_file'])),
        inventory_session_factory=RuntimeSession,security_session_factory=RuntimeSession,
        discovery_policy=discovery_policy,discovery_leader_factory=connect if discovery_policy and mode!='blocked' else None,
        discovery_journal=journal,discovery_mode=mode,discovery_controller_factory=controller_factory,identifier_closer=closer)
    app.extensions['discovery']['portal_policy'] = portal_policy
    holder['app']=app
    if not rollback:
        app.config['PROXMOX_CONFIG_FILE'] = os.environ.get('LIVENET_PROXMOX_CONFIG')
    app.config['NETWORK_ADMISSIONS_BLOCKED']=required[0] and mode=='blocked'
    app.config['DEPLOYMENT_ENVIRONMENT']=settings.values['environment']
    app.config['DEPLOYMENT_VERSION']=os.environ.get('LIVENET_RELEASE_VERSION')
    monitoring_targets = os.environ.get('LIVENET_MONITORING_TARGETS')
    if monitoring_targets and not rollback:
        from app.monitoring.targets import load_targets
        try:
            app.config['MONITORING_TARGETS'] = load_targets(monitoring_targets)
        except (OSError, ValueError):
            app.logger.warning('Monitoring check allowlist unavailable')
    app.extensions['network_mode']=mode
    SecurityPolicy.load(app.config)
    app.wsgi_app=TrustedProxy(app.wsgi_app,enabled=False,peers=(),authority='')
    dist=Path(frontend_dist or settings.values['frontend_dist'])

    @app.get('/')
    @app.get('/<path:path>')
    def frontend(path=''):
        if path=='api' or path.startswith('api/'):abort(404)
        if path in {'','login','login/','dashboard','dashboard/','inventory','inventory/','monitoring','monitoring/','alerts','alerts/','admin','admin/'} or path.startswith('inventory/') or path=='discovery' or path.startswith('discovery/'):
            response=send_from_directory(dist,'index.html')
            response.headers['Cache-Control']='no-store'
            return response
        if path.startswith('.') or any(part.startswith('.') for part in Path(path).parts):abort(404)
        return send_from_directory(dist,path)

    @app.after_request
    def headers(response):
        response.headers['X-Content-Type-Options']='nosniff'
        response.headers['Referrer-Policy']='same-origin'
        return response
    return app
