"""Explicit administrative installer and DEV HTTPS server. No work on import."""
import argparse
import getpass
import json
import logging
import os
from pathlib import Path
import secrets

from app.dedicated import _secret
from installation import Refused,require
from installation.config import Settings,private_directory
from installation.runner import identity,revisions,validate_tables,migrate,reconcile


def init_config(args):
    directory=Path(args.directory).resolve()
    root=Path(__file__).resolve().parents[2]
    require(directory!=root and root not in directory.parents,'SECRETS_OUTSIDE_GIT_REQUIRED')
    directory=private_directory(directory)
    require(not any(directory.iterdir()),'NEW_PRIVATE_DIRECTORY_REQUIRED')
    value=dict(version=1,environment='DEV',
        database=dict(host=args.host,port=args.port,name=args.database,system_identifier=args.system_identifier,sslmode='disable',ca_file=None),
        roles=dict(admin=args.admin_role,migrator=args.migrator_role,runtime=args.runtime_role),
        password_files=dict(admin=str(Path(args.admin_password_file).resolve()),
            migrator=str(directory/'migrator_password'),runtime=str(directory/'runtime_password')),
        state_dir=str(directory/'operations'),csrf_key_file=str(directory/'csrf_key'),
        frontend_dist=str(Path(args.frontend_dist).resolve()),https=dict(origin=args.origin,bind=args.bind,port=args.https_port,
            certificate=str(directory/'server.crt'),key=str(directory/'server.key')))
    path=directory/'installation.json'
    Settings.from_mapping(value)
    for name in ('migrator_password','runtime_password','csrf_key','initial_password'):
        fd=os.open(directory/name,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600)
        with os.fdopen(fd,'w') as output:output.write(secrets.token_urlsafe(48))
    fd=os.open(path,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600)
    with os.fdopen(fd,'w') as output:json.dump(value,output,indent=2);output.write('\n')
    Settings.load(path)
    return dict(state='CONFIGURATION_CREATED',configuration=str(path))


def inspect(settings):
    connection=settings.connect('admin')
    try:
        target=identity(connection,settings,'admin',require_pin=False)
        state=revisions(connection)
        return dict(state='OBSERVED',database=target['database'],system_identifier=target['sid'],
            server_version_num=target['version'],revisions=state)
    finally:connection.close()


def serve(settings,config_file):
    from ipaddress import ip_address
    from installation.https import run_dev_https, LOG
    from installation.runtime import create_standard_app
    require(settings.values['environment']=='DEV','USE_PRODUCTION_WSGI_SERVER_OUTSIDE_DEV')
    https=settings.values['https'];address=ip_address(https['bind'])
    require((address.is_private or address.is_loopback) and not address.is_unspecified and not address.is_multicast,'INTERNAL_BIND_REQUIRED')
    # Validate the private key file's ownership/mode without returning its bytes.
    _secret(https['key'])
    logging.getLogger('werkzeug').setLevel(logging.ERROR)
    if not LOG.handlers:
        handler=logging.StreamHandler()
        handler.setFormatter(logging.Formatter('%(message)s'))
        LOG.addHandler(handler)
    LOG.setLevel(logging.INFO)
    LOG.propagate=False
    run_dev_https(str(address),https['port'],lambda: create_standard_app(config_file),
        https['certificate'],https['key'])


def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    commands=parser.add_subparsers(dest='command',required=True)
    init=commands.add_parser('init-config',help='Create only private configuration/secret files, never a database')
    init.add_argument('--directory',required=True);init.add_argument('--host',required=True)
    init.add_argument('--port',type=int,default=5432);init.add_argument('--database',required=True)
    init.add_argument('--admin-role',required=True);init.add_argument('--admin-password-file',required=True)
    init.add_argument('--migrator-role',default='livenet_migrator');init.add_argument('--runtime-role',default='livenet_runtime')
    init.add_argument('--system-identifier');init.add_argument('--origin',default='https://localhost:8443')
    init.add_argument('--bind',default='127.0.0.1');init.add_argument('--https-port',type=int,default=8443)
    init.add_argument('--frontend-dist',required=True)
    for name in ('inspect','inspect-identifiers','backup','provision','migrate','reconcile','grant-runtime','grant-inventory-map','grant-inventory-details','grant-proxmox-import','prepare-discovery','install-discovery-portal','install-monitoring-portal','initial-user','install','serve','discovery-recover'):
        command=commands.add_parser(name)
        command.add_argument('--config',required=True)
        if name=='discovery-recover':
            command.add_argument('--confirm-reviewed',action='store_true',required=True)
            command.add_argument('--previous-pid',type=int)
            command.add_argument('--previous-start-ticks')
            command.add_argument('--previous-boot-id')
        if name=='backup':command.add_argument('--output',required=True)
        if name=='migrate':
            command.add_argument('--application-from',required=True)
            command.add_argument('--security-from',required=True)
            command.add_argument('--chain',choices=('all','application','security'),default='all')
        if name in {'initial-user','install'}:
            command.add_argument('--login',required=True);command.add_argument('--password-file')
            command.add_argument('--resource-name')
    monitor=commands.add_parser('monitor-serve',help='Independent opt-in Monitoring process; never starts with HTTPS')
    monitor.add_argument('--config',required=True)
    pilot=commands.add_parser('monitor-pilot',help='Run Monitoring DEV independently of HTTPS with controlled Discovery')
    pilot.add_argument('--config',required=True)
    bootstrap=commands.add_parser('bootstrap-security-admin',help='One-use offline first security administrator; never starts services')
    bootstrap.add_argument('--config',required=True)
    bootstrap.add_argument('--authority-file',required=True)
    bootstrap.add_argument('--authority-sha256',required=True)
    bootstrap.add_argument('--confirm-first-security-admin',action='store_true',required=True)
    bootstrap.add_argument('--reconcile',action='store_true',help='Observe/reconcile a pending attempt without repeating account creation')
    args=parser.parse_args(argv)
    logging.getLogger('sqlalchemy.engine').setLevel(logging.WARNING)
    try:
        if args.command=='monitor-serve':
            from installation.monitoring import monitor_serve
            return monitor_serve(args.config)
        if args.command=='monitor-pilot':
            from installation.monitoring_pilot import monitor_pilot
            return monitor_pilot(args.config)
        if args.command=='bootstrap-security-admin':
            from installation.security_bootstrap import bootstrap
            result=bootstrap(args.config,args.authority_file,args.authority_sha256,reconcile=args.reconcile)
            print(json.dumps(result,sort_keys=True));return 0
        if args.command=='init-config':result=init_config(args)
        else:
            settings=Settings.load(args.config)
            if args.command=='inspect':result=inspect(settings)
            elif args.command=='inspect-identifiers':
                from installation.admin import inspect_identifiers
                result=inspect_identifiers(settings)
                print(json.dumps(result,sort_keys=True));return 78 if result['state']=='BLOCKED' else 0
            elif args.command=='migrate':result=migrate(settings,expected_application=args.application_from,expected_security=args.security_from,chain=args.chain)
            elif args.command=='reconcile':result=reconcile(settings)
            elif args.command=='serve':serve(settings,args.config);return 0
            elif args.command=='install-discovery-portal':
                from installation.discovery_portal import install_discovery_portal
                result=install_discovery_portal(settings)
            elif args.command=='install-monitoring-portal':
                from installation.monitoring_portal import install_monitoring_portal
                result=install_monitoring_portal(settings)
            elif args.command=='discovery-recover':
                from installation.discovery import recover
                previous=None
                supplied=(args.previous_pid,args.previous_start_ticks,args.previous_boot_id)
                if any(v is not None for v in supplied):
                    require(all(v is not None for v in supplied),'PREVIOUS_INSTANCE_IDENTITY_REQUIRED')
                    previous=dict(pid=args.previous_pid,start_ticks=args.previous_start_ticks,
                                  boot_id=args.previous_boot_id,instance='00000000-0000-0000-0000-000000000000')
                result=recover(settings,previous=previous)
            else:
                from installation.admin import (
                    provision, grants, initial_user, backup, prepare_discovery,
                    grant_inventory_map, grant_inventory_details,
                )
                if args.command=='backup':result=backup(settings,args.output)
                elif args.command=='provision':result=provision(settings)
                elif args.command=='grant-runtime':result=grants(settings)
                elif args.command=='grant-inventory-details':result=grant_inventory_details(settings)
                elif args.command in {'grant-inventory-map','grant-proxmox-import'}:
                    result=grant_inventory_map(settings,proxmox_import=args.command=='grant-proxmox-import')
                elif args.command=='prepare-discovery':result=prepare_discovery(settings)
                else:
                    if args.password_file:password=_secret(args.password_file)
                    else:
                        password=getpass.getpass('Initial account password: ')
                        require(password==getpass.getpass('Confirm password: '),'PASSWORD_CONFIRMATION_FAILED')
                    if args.command=='install':
                        provisioned=provision(settings)
                        migrated=migrate(settings,expected_application='base',expected_security='base')
                        granted=grants(settings)
                        seeded=initial_user(settings,args.login,password,resource_name=args.resource_name)
                        result=dict(state='CONFIRMED',provision=provisioned,migrate=migrated,runtime=granted,initial_user=seeded)
                    else:result=initial_user(settings,args.login,password,resource_name=args.resource_name)
        print(json.dumps(result,sort_keys=True));return 0
    except BaseException as exc:
        result=dict(state='REFUSED_OR_UNCERTAIN',exception_class=type(exc).__name__)
        if type(exc) is Refused:result['code']=str(exc)
        print(json.dumps(result,sort_keys=True));return 78


if __name__=='__main__':raise SystemExit(main())
