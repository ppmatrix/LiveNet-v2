"""One-use offline security administrator bootstrap. No HTTP/import-time effects."""
from datetime import datetime,timezone
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import socket
import stat
from uuid import UUID,uuid5

from sqlalchemy import text
from sqlalchemy.orm import Session

from app.dedicated import _secret
from app.security.models import LocalUser,GlobalRoleGrant
from app.security.service import hash_password,verify_password
from app.audit.service import record_audit_event
from installation import require,Refused
from installation.config import Settings,private_directory
from installation.runner import locked,identity,Journal

LOGIN='security-admin'
ROLE='security_admin'
KIND='security-admin-bootstrap'
SEAL='security.admin_bootstrap.completed'
PURPOSE='LiveNet/SEC-RBAC-03A/first-security-admin'
SOURCE_ROOT=Path(__file__).resolve().parents[2]


def local_host():
    return dict(hostname=socket.gethostname(),machine_id_sha256=hashlib.sha256(Path('/etc/machine-id').read_bytes().strip()).hexdigest())


def private_json(path):
    p=Path(path)
    require(p.is_absolute() and not any(q.is_symlink() for q in (p,*p.parents)),'BOOTSTRAP_PRIVATE_PATH')
    require(p.resolve()!=SOURCE_ROOT and SOURCE_ROOT not in p.resolve().parents,'BOOTSTRAP_OUTSIDE_SOURCE')
    info=p.lstat();parent=p.parent.stat()
    require(stat.S_ISREG(info.st_mode) and info.st_uid==os.getuid() and stat.S_IMODE(info.st_mode)==0o600,'BOOTSTRAP_PRIVATE_FILE')
    require(parent.st_uid==os.getuid() and stat.S_IMODE(parent.st_mode)==0o700,'BOOTSTRAP_PRIVATE_DIRECTORY')
    raw=_secret(p)
    def pairs(items):
        value={}
        for key,item in items:
            require(key not in value,'BOOTSTRAP_DUPLICATE_KEY');value[key]=item
        return value
    return json.loads(raw,object_pairs_hook=pairs),hashlib.sha256(p.read_bytes()).hexdigest()


def authority(config_file,authority_file,expected_sha256):
    config,config_sha=private_json(config_file);settings=Settings.from_mapping(config)
    approval,digest=private_json(authority_file)
    require(isinstance(expected_sha256,str) and re.fullmatch('[0-9a-f]{64}',expected_sha256) and digest==expected_sha256,'BOOTSTRAP_AUTHORITY_DIGEST')
    fields={'version','purpose','operation_id','operation_reference','environment','database','system_identifier','admin_role','uid','host','config_sha256','not_before','expires_at'}
    require(isinstance(approval,dict) and set(approval)==fields and type(approval['version']) is int and approval['version']==1,'BOOTSTRAP_AUTHORITY_FIELDS')
    require(approval['purpose']==PURPOSE and settings.values['environment']==approval['environment'] and approval['environment'] in {'DEV','STAGING'},'BOOTSTRAP_ENVIRONMENT')
    require(approval['database']==settings.values['database']['name'] and approval['system_identifier']==settings.values['database']['system_identifier'] and approval['system_identifier'] is not None,'BOOTSTRAP_AUTHORITY_DATABASE')
    require(approval['admin_role']==settings.values['roles']['admin'] and type(approval['uid']) is int and approval['uid']==os.getuid()==os.geteuid() and approval['host']==local_host(),'BOOTSTRAP_LOCAL_AUTHORITY')
    require(config_sha==approval['config_sha256'],'BOOTSTRAP_CONFIGURATION_CHANGED')
    require(isinstance(approval['operation_reference'],str) and re.fullmatch('[A-Za-z0-9][A-Za-z0-9._:/-]{0,127}',approval['operation_reference']),'BOOTSTRAP_OPERATION_REFERENCE')
    require(str(UUID(approval['operation_id']))==approval['operation_id'],'BOOTSTRAP_OPERATION_ID')
    try:
        start=datetime.fromisoformat(approval['not_before']);end=datetime.fromisoformat(approval['expires_at']);now=datetime.now(timezone.utc)
        require(start.utcoffset().total_seconds()==end.utcoffset().total_seconds()==0 and start<=now<end and 0<(end-start).total_seconds()<=3600,'BOOTSTRAP_AUTHORITY_EXPIRED')
    except (ValueError,TypeError,AttributeError):raise Refused('BOOTSTRAP_AUTHORITY_TIME') from None
    _secret(settings.values['password_files']['admin'])  # external DB credential, never an app session
    return settings,approval,digest


def pin(connection,settings):
    receipt=identity(connection,settings,'admin')
    require(connection.execute(text('SELECT a.version_num,s.version_num FROM public.alembic_version a CROSS JOIN public.alembic_security_version s')).one()==('d003a01a7230','b12d01a7230'),'BOOTSTRAP_SCHEMA_REQUIRED')
    for table in ('security.local_users','security.global_role_grants','audit.events'):
        require(connection.execute(text("SELECT has_table_privilege(current_user,:t,'SELECT') AND has_table_privilege(current_user,:t,'INSERT')"),dict(t=table)).scalar_one(),'BOOTSTRAP_ADMIN_AUTHORITY_REQUIRED')
    return receipt


def state(c,record=None):
    seals=c.execute(text('SELECT id,entity_id,changes,context FROM audit.events WHERE action=:a'),dict(a=SEAL)).mappings().all()
    if record is None:
        require(not seals,'BOOTSTRAP_ALREADY_COMPLETED')
        require(c.execute(text("SELECT count(*) FROM security.global_role_grants WHERE role='security_admin'")).scalar_one()==0,'BOOTSTRAP_ADMIN_ALREADY_EXISTS')
        require(c.execute(text("SELECT count(*) FROM security.local_users WHERE login='security-admin'")).scalar_one()==0,'BOOTSTRAP_USERNAME_EXISTS')
        return 'EMPTY'
    user=c.execute(text('SELECT id,login,status,password_hash FROM security.local_users WHERE id=CAST(:u AS uuid) OR login=:l'),dict(u=record['user_id'],l=LOGIN)).mappings().all()
    grants=c.execute(text('SELECT id,user_id,role,scope_type,scope_id FROM security.global_role_grants WHERE user_id=CAST(:u AS uuid) OR id=CAST(:g AS uuid)'),dict(u=record['user_id'],g=record['grant_id'])).mappings().all()
    events=c.execute(text('SELECT id,action,entity_id,actor_type,actor_id,context FROM audit.events WHERE id IN (CAST(:a AS uuid),CAST(:b AS uuid),CAST(:s AS uuid))'),dict(a=record['events'][0],b=record['events'][1],s=record['events'][2])).mappings().all()
    if not user and not grants and not events and not seals:return 'EMPTY'
    require(len(user)==len(grants)==len(seals)==1 and len(events)==3,'BOOTSTRAP_PERSISTENCE_INCONSISTENT')
    u,g=user[0],grants[0]
    require(str(u['id'])==record['user_id'] and u['login']==LOGIN and u['status']=='active' and str(g['id'])==record['grant_id'] and str(g['user_id'])==record['user_id'] and g['role']==ROLE and g['scope_type']=='global' and g['scope_id'] is None,'BOOTSTRAP_IDENTITY_INCONSISTENT')
    expected=dict(zip(record['events'],('security.user.created','security.role.granted',SEAL)))
    entities=dict(zip(record['events'],(record['user_id'],record['grant_id'],record['authority_id'])))
    require(all(expected.get(str(e['id']))==e['action'] and str(e['entity_id'])==entities[str(e['id'])] and e['actor_type']=='installation_administrator' and e['actor_id'] is None and e['context']==record['audit_context'] for e in events),'BOOTSTRAP_AUDIT_INCONSISTENT')
    require(str(seals[0]['id'])==record['events'][2] and seals[0]['changes']==dict(user_id=record['user_id'],grant_id=record['grant_id'],login=LOGIN,role=ROLE),'BOOTSTRAP_SEAL_INCONSISTENT')
    credential,_=private_json(record['credential_file'])
    require(set(credential)=={'authority_id','user_id','login','password'} and credential['authority_id']==record['authority_id'] and credential['user_id']==record['user_id'] and credential['login']==LOGIN and verify_password(u['password_hash'],credential['password']),'BOOTSTRAP_CREDENTIAL_UNCONFIRMED')
    return 'COMMITTED'


def credential(record):
    path=Path(record['credential_file']);private_directory(path.parent)
    if path.exists():
        value,_=private_json(path)
        require(set(value)=={'authority_id','user_id','login','password'} and value['authority_id']==record['authority_id'] and value['user_id']==record['user_id'] and value['login']==LOGIN and isinstance(value['password'],str) and re.fullmatch('[A-Za-z0-9_-]{64}',value['password']),'BOOTSTRAP_CREDENTIAL_BINDING')
        return value['password']
    password=secrets.token_urlsafe(48)
    fd=os.open(path,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600)
    with os.fdopen(fd,'w') as f:
        json.dump(dict(authority_id=record['authority_id'],user_id=record['user_id'],login=LOGIN,password=password),f,sort_keys=True);f.write('\n');f.flush();os.fsync(f.fileno())
    fd=os.open(path.parent,os.O_RDONLY|os.O_DIRECTORY)
    try:os.fsync(fd)
    finally:os.close(fd)
    return password


def independent(settings,record,*,known_rollback=False):
    with settings.connect('admin') as c:
        c.execute(text('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY'));pin(c,settings)
        observed=state(c,record)
        if observed=='EMPTY':
            gone=c.execute(text('SELECT NOT EXISTS(SELECT FROM pg_stat_activity WHERE pid=:p)'),dict(p=record['backend_pid'])).scalar_one()
            require(known_rollback or gone,'BOOTSTRAP_COMMIT_STILL_UNCERTAIN')
            # No seal/name/admin may have been established by another authority.
            state(c)
        return observed


def bootstrap(config_file,authority_file,authority_sha256,*,reconcile=False):
    settings,approval,digest=authority(config_file,authority_file,authority_sha256)
    with locked(settings,'admin') as (c,target):
        pin(c,settings);c.rollback()
        journal=Journal(settings)
        if reconcile:
            require(journal.marker.is_file(),'BOOTSTRAP_NO_PENDING_OPERATION')
            record,_=private_json(journal.marker)
            require(record['kind']==KIND and record['authority_id']==approval['operation_id'] and record['database']==target['database'] and record['system_identifier']==target['sid']
                    and record['principal']==target['principal'] and record['uid']==os.getuid() and record['host']==approval['host'],'BOOTSTRAP_RECONCILIATION_BINDING')
            outcome=independent(settings,record)
            # A fresh, time-bounded authorization for the SAME operation may
            # reconcile an old attempt. Preserve its original audit binding.
            record['reconciliation_authority_sha256']=digest
            record['reconciliation_reference']=approval['operation_reference']
            journal.finish(record,'RECONCILED_COMMITTED' if outcome=='COMMITTED' else 'RECONCILED_ROLLED_BACK')
            return dict(state=record['state'],user_id=record['user_id'],role=ROLE,credential_file=record['credential_file'],operation_id=record['operation_id'])
        require(not journal.marker.exists(),'BOOTSTRAP_RECOVERY_REQUIRED')
        tx=c.begin();record=None;session=None;sent=False;known_rollback=False;error=None
        try:
            c.execute(text("SET LOCAL statement_timeout='5s'"));c.execute(text("SET LOCAL lock_timeout='2s'"))
            # Same quiet-credential boundary as installer provisioning. Refuse
            # before credentials/DML if the external DB authority cannot set it.
            for setting in ("log_statement='none'","log_min_error_statement='panic'",
                            'log_parameter_max_length=0','log_parameter_max_length_on_error=0',
                            'log_min_duration_statement=-1'):
                c.execute(text('SET LOCAL '+setting))
            require(c.execute(text("SELECT pg_try_advisory_xact_lock(hashtextextended('LiveNet/SEC-RBAC-01/administration',0))")).scalar_one(),'BOOTSTRAP_CONCURRENT_RBAC')
            state(c)
            authority_id=UUID(approval['operation_id']);user_id=uuid5(authority_id,LOGIN);grant_id=uuid5(authority_id,'grant')
            events=[str(uuid5(authority_id,n)) for n in ('user-created','role-granted','bootstrap-sealed')]
            output=private_directory(journal.directory/'security-admin-bootstrap')/str(authority_id)
            record=journal.begin(KIND,target,dict(bootstrap=False),dict(bootstrap=True),authority_id=str(authority_id),authority_sha256=digest,user_id=str(user_id),grant_id=str(grant_id),events=events,credential_file=str(output/'credential.json'),principal=target['principal'],uid=os.getuid(),host=approval['host'])
            record['audit_context']=dict(operation_id=record['operation_id'],authority_id=str(authority_id),operation_reference=approval['operation_reference'],authority_sha256=digest,principal=target['principal'],uid=os.getuid(),host=approval['host'])
            journal.finish(record,'PREPARED')
            password=credential(record)
            session=Session(bind=c,expire_on_commit=False)
            session.add(LocalUser(id=user_id,login=LOGIN,password_hash=hash_password(password),status='active'))
            session.flush()
            session.add(GlobalRoleGrant(id=grant_id,user_id=user_id,role=ROLE,scope_type='global',scope_id=None))
            for index,(action,entity_type,entity_id,changes) in enumerate((
                ('security.user.created','security.user',user_id,dict(login=LOGIN,status='active')),
                ('security.role.granted','security.global_role_grant',grant_id,dict(user_id=str(user_id),role=ROLE,scope_type='global')),
                (SEAL,'security.bootstrap',authority_id,dict(user_id=str(user_id),grant_id=str(grant_id),login=LOGIN,role=ROLE)))):
                event=record_audit_event(session,actor_type='installation_administrator',action=action,entity_type=entity_type,entity_id=entity_id,outcome='success',changes=changes,context=record['audit_context']);event.id=UUID(events[index])
            session.flush();journal.finish(record,'COMMIT_INTENT');sent=True;tx.commit()
        except BaseException as exc:
            error=exc
            if tx.is_active:
                try:tx.rollback();known_rollback=True
                except BaseException:pass
            if not sent and not known_rollback:
                # ORM flush errors may have rolled back the external root
                # already. No COMMIT was attempted; explicitly reset it before
                # accepting an independently observed empty outcome.
                try:c.rollback();known_rollback=True
                except BaseException:pass
        finally:
            if session is not None:session.close()
        if record is None:
            if error is not None:raise error
            raise Refused('BOOTSTRAP_NOT_PREPARED')
        try:outcome=independent(settings,record,known_rollback=known_rollback)
        except BaseException:
            journal.finish(record,'UNKNOWN_REQUIRES_RECONCILIATION')
            raise Refused('BOOTSTRAP_RECOVERY_REQUIRED') from None
        if outcome=='COMMITTED':
            journal.finish(record,'CONFIRMED')
            return dict(state='CONFIRMED',user_id=record['user_id'],login=LOGIN,roles=[ROLE],operation_id=record['operation_id'],audit_event_ids=record['events'],credential_file=record['credential_file'],seal_persistent=True)
        journal.finish(record,'RECONCILED_ROLLED_BACK')
        raise Refused('BOOTSTRAP_ROLLED_BACK') from None
