"""Monitoring HTTP API; no worker, socket or scheduler imports."""
from datetime import datetime, timezone
import ipaddress
import json
import re
from uuid import UUID, uuid5

from flask import Blueprint, current_app, request, jsonify, url_for
from sqlalchemy import select, func, text, true
from sqlalchemy.exc import DBAPIError
from sqlalchemy.sql.elements import ColumnElement
from werkzeug.exceptions import HTTPException

from app.inventory.models import Resource, ResourceIdentifier
from .targets import PRIVATE_NETWORKS
from app.security.errors import SecurityError
from .models import Check, CheckVersion, Result, Transition

bp=Blueprint('monitoring',__name__)
PREFIX='/api/v1/inventory/resources/<resource_id>/monitoring/checks'


class Problem(Exception):
    def __init__(self,status,code):self.status,self.code=status,code


def uuid(value):
    try:
        if not isinstance(value,str) or str(UUID(value))!=value:raise ValueError()
        return UUID(value)
    except (ValueError,TypeError,AttributeError):raise Problem(400,'invalid_request') from None


def caller(write=False,operator=False):
    runtime=current_app.extensions['security'];user=runtime.authenticated()
    if user is None:raise Problem(401,'unauthenticated')
    role='monitoring_operator' if operator else 'monitoring_editor' if write else 'monitoring_reader'
    if role not in user.roles:raise Problem(403,'forbidden')
    deps=current_app.extensions['inventory'];identity=deps.access.resolve_identity()
    if identity is None or identity.actor_id!=user.id:raise Problem(403,'forbidden')
    scope=deps.access.update_scope(identity) if write else deps.access.read_scope(identity)
    if scope is None:raise Problem(403,'forbidden')
    if not isinstance(scope,ColumnElement):raise RuntimeError('Invalid Inventory scope')
    return deps,identity,scope


def parent(session,rid,scope):
    row=session.scalar(select(Resource).where(Resource.id==rid,scope))
    if row is None:raise Problem(404,'not_found')
    return row


def check_parent(session,rid,cid):
    if session.scalar(select(Check.__table__.c.id).where(Check.__table__.c.id==cid,Check.__table__.c.resource_id==rid)) is None:
        raise Problem(404,'not_found')


def paging(history=False, extra=()):
    allowed={'page','per_page'}|({'from','to'} if history else set())|set(extra)
    if set(request.args)-allowed or any(len(request.args.getlist(k))!=1 for k in request.args):raise Problem(400,'invalid_request')
    values={}
    for key,default,maximum in (('page','1',2147483647),('per_page','20',100)):
        v=request.args.get(key,default)
        if not re.fullmatch('[1-9][0-9]{0,9}',v) or int(v)>maximum:raise Problem(400,'invalid_request')
        values[key]=int(v)
    for key in ('from','to'):
        if key in request.args:
            try:
                t=datetime.fromisoformat(request.args[key])
                if t.tzinfo is None or not request.args[key].endswith(('Z','+00:00')):raise ValueError()
                values[key]=t.astimezone(timezone.utc)
            except ValueError:raise Problem(400,'invalid_request') from None
    if 'from' in values and 'to' in values and values['from']>=values['to']:raise Problem(400,'invalid_request')
    return values


def body(action):
    request.max_content_length=16384
    if request.mimetype!='application/json':raise Problem(415,'unsupported_media_type')
    def pairs(items):
        value={}
        for key,item in items:
            if key in value:raise Problem(400,'invalid_request')
            value[key]=item
        return value
    try:data=json.loads(request.get_data(),object_pairs_hook=pairs,parse_constant=lambda _:(_ for _ in ()).throw(ValueError()))
    except (ValueError,UnicodeError):raise Problem(400,'invalid_request') from None
    if not isinstance(data,dict):raise Problem(400,'invalid_request')
    allowed={'identifier_id','namespace','port','interval_seconds','timeout_ms'} if action in ('create','patch','add') else set()
    if action=='add':
        allowed |= {'activate', 'authorize_port'}
        if (type(data.get('activate')) is not bool or type(data.get('authorize_port', False)) is not bool
                or data.get('authorize_port') and not data['activate']):
            raise Problem(400, 'invalid_request')
    if action=='target':
        allowed={'identifier_id','port'}
        if set(data)!=allowed:raise Problem(400,'invalid_request')
    if set(data)-allowed or (action in ('create','add') and not {'identifier_id','namespace','port'}<=set(data)) or (action=='patch' and not data):raise Problem(400,'invalid_request')
    if 'identifier_id' in data:uuid(data['identifier_id'])
    if 'namespace' in data and (not isinstance(data['namespace'],str) or re.fullmatch('[a-z0-9][a-z0-9._:-]{0,254}',data['namespace']) is None):raise Problem(400,'invalid_namespace')
    for key,lo,hi in (('port',1,65535),('interval_seconds',30,2147483647),('timeout_ms',1,10000)):
        if key in data and (type(data[key]) is not int or not lo<=data[key]<=hi):raise Problem(400,'invalid_request')
    return data


def view(session,cid):
    value=session.scalar(text('SELECT monitoring.check_view(:id)'),dict(id=cid))
    if value is None:raise Problem(404,'not_found')
    return with_effective_state(value)


def with_effective_state(value):
    condition=value['operational_condition'];fresh=value['freshness']
    value['effective_state']=('disabled' if condition=='disabled' else 'blocked' if condition.startswith('blocked_')
        else 'unknown' if fresh=='clock_uncertain' else 'stale' if fresh=='stale' else value['confirmed_state'])
    return value


def etag(cid,version):return f'"mon-check:{cid}:{version}"'


def readonly(session):session.execute(text('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY'))


def service_status(session):
    """Read existing grants/catalogs only; a leader lock is not a READY proof.

    This aggregate intentionally exposes no worker identity or credentials. The
    database predicate prevents a leader in another installation being counted.
    Neither reading this status nor enabling a check starts a worker.
    """
    row=session.execute(text("""SELECT statement_timestamp() AS observed_at,
      (network_control.runtime_contract(NULL)->>'paused')::boolean AS network_paused,
      EXISTS(SELECT FROM pg_catalog.pg_locks l JOIN pg_catalog.pg_stat_activity a ON a.pid=l.pid
        WHERE l.locktype='advisory' AND l.granted AND l.mode='ExclusiveLock'
        AND l.classid::bigint=0 AND l.objid::bigint=701030114 AND l.objsubid=1
        AND l.database=a.datid AND a.datname=current_database()
        AND a.usename='livenet_monitoring_worker') AS leader_present""")).mappings().one()
    return dict(state='leader_present' if row['leader_present'] else 'inactive',
                network_paused=row['network_paused'],observed_at=row['observed_at'].isoformat())


def portal_targets(session):
    return session.scalar(text("""SELECT COALESCE(has_function_privilege(
        to_regprocedure('network_control.authorize_monitoring_target(uuid,uuid,uuid,text,inet,integer)'),
        'EXECUTE'),false)"""))


def exact_target(session, rid, identifier, namespace, ipv4, port):
    return session.scalar(text("""SELECT network_control.monitoring_target(
        :rid,:identifier,:namespace,CAST(:ipv4 AS inet),:port)"""),
        dict(rid=rid, identifier=identifier, namespace=namespace, ipv4=ipv4, port=port)) is True


def configured_target_allowed(session,cid,portal):
    """Refuse before committing any change, including the audit and receipt."""
    c,v=Check.__table__.c,CheckVersion.__table__.c
    row=session.execute(select(c.resource_id,v.identifier_id,v.namespace,func.host(v.target_ipv4),v.port).where(
        c.id==cid,v.check_id==c.id,v.revision==c.current_revision)).one()
    rid, identifier, namespace, address, port = row
    contract = session.scalar(select(func.network_control.runtime_contract(namespace)))
    if scope_restriction(contract['binding'], address, port, contract.get('monitoring_scope')):
        raise Problem(409,'target_outside_scope' if portal else 'target_not_allowed')
    if portal and (current_app.config.get('MONITORING_TARGETS') or {}).get(cid) != (namespace,address,port):
        if not exact_target(session, rid, identifier, namespace, address, port):
            raise Problem(409,'target_authorization_required')


def address_allowed(binding, ipv4):
    address=ipaddress.IPv4Address(ipv4)
    networks=[ipaddress.IPv4Network(n,strict=True) for n in binding['networks']]
    return any(address in n and (n.prefixlen>=31 or address not in (n.network_address,n.broadcast_address))
               for n in networks)


def target_allowed(binding, ipv4, port):
    return isinstance(binding,dict) and port in binding['ports'] and address_allowed(binding,ipv4)


@bp.errorhandler(Exception)
def errors(error):
    if isinstance(error,Problem):status,code=error.status,error.code
    elif isinstance(error,SecurityError):status,code=error.code,error.error_code
    elif isinstance(error,HTTPException):status,code=error.code,'invalid_request'
    elif isinstance(error,DBAPIError):
        state=getattr(error.orig,'sqlstate',None)
        msg=getattr(getattr(error.orig,'diag',None),'message_primary','')
        known={'MON_VERSION_CONFLICT':'version_conflict','MON_IDEMPOTENCY_CONFLICT':'idempotency_conflict',
               'MON_CHECK_MUST_BE_DISABLED':'check_must_be_disabled','MON_NOT_DISABLED':'check_must_be_disabled',
               'MON_IDENTIFIER_CLOSING':'identifier_closed','MON_INVALID_TARGET':'invalid_target','MON_TARGET_OUTSIDE_SCOPE':'target_outside_scope','MON_TARGET_AUTHORIZATION_PAUSED':'target_authorization_paused',
               'MON_RESOURCE_ARCHIVED':'resource_archived','MON_TARGET_NOT_ALLOWED':'target_not_allowed',
               'MON_NOT_FOUND':'not_found'}
        if msg in known:code=known[msg];status=404 if code=='not_found' else 409
        elif state=='42501':status,code=403,'forbidden'
        elif state in ('23503','23514','22P02','22003'):status,code=409,'invalid_target'
        else:status,code=503,'monitoring_unavailable'
    else:status,code=503,'monitoring_unavailable'
    return jsonify(error=dict(code=code,message='Não foi possível concluir a operação de disponibilidade.')),status


@bp.get('/api/v1/monitoring/resource-availability')
def resource_availability():
    deps, _, scope = caller()
    if set(request.args)-{'resource_id'} or len(request.args.getlist('resource_id'))>1:
        raise Problem(400, 'invalid_request')
    resource_id = uuid(request.args['resource_id']) if 'resource_id' in request.args else None
    checks = Check.__table__
    query = select(checks.c.resource_id, func.monitoring.check_view(checks.c.id)).select_from(
        checks.join(Resource, Resource.id == checks.c.resource_id),
    ).where(scope)
    if resource_id is not None:
        query = query.where(checks.c.resource_id == resource_id)
    states = {}
    with deps.open_session() as session, session.begin():
        readonly(session)
        for resource_id, value in session.execute(query):
            state = states.setdefault(resource_id, 'unknown')
            if state == 'down' or value is None:
                continue
            effective = with_effective_state(value)['effective_state']
            if value['freshness'] == 'fresh' and value['last_result'] is not None and effective in ('up', 'down'):
                # Any fresh failure wins. Without one, a fresh success confirms availability.
                states[resource_id] = effective
    response = jsonify(items=[{'resource_id': str(resource_id), 'state': state}
                              for resource_id, state in states.items()])
    response.headers['Cache-Control'] = 'no-store'
    return response


@bp.get('/api/v1/monitoring/overview')
def overview():
    deps, _, scope = caller()
    query = paging()
    checks, results = Check.__table__, Result.__table__
    resources = checks.join(Resource, Resource.id == checks.c.resource_id)
    latest = (select(results.c.technical_code).where(results.c.check_id == checks.c.id,
              results.c.revision == checks.c.current_revision)
              .order_by(results.c.completed_at.desc(), results.c.id.desc()).limit(1)
              .correlate(checks).lateral())
    code = latest.c.technical_code
    page = (select(checks.c.id, checks.c.created_at, Resource.display_name).select_from(resources).where(scope)
            .order_by(checks.c.created_at.desc(), checks.c.id.desc())
            .offset((query['page']-1)*query['per_page']).limit(query['per_page']).subquery())
    with deps.open_session() as session, session.begin():
        readonly(session)
        summary = dict(session.execute(select(
            func.count().label('total'),
            func.count().filter(checks.c.enabled).label('enabled'),
            func.count().filter(~checks.c.enabled).label('disabled'),
            func.count().filter(code == 'connected').label('connected'),
            func.count().filter(code != 'connected').label('failed'),
            func.count().filter(code.is_(None)).label('no_results'),
        ).select_from(resources.outerjoin(latest, true())).where(scope)).mappings().one())
        views = session.execute(select(page.c.display_name, func.monitoring.check_view(page.c.id))
                                .select_from(page).order_by(page.c.created_at.desc(), page.c.id.desc())).all()
        targets = current_app.config.get('MONITORING_TARGETS')
        bindings = {}
        portal = portal_targets(session)
        items = []
        for name, value in views:
            value = with_effective_state(value)
            ns, ipv4, port = value['namespace'], value['ipv4'], value['port']
            if ns not in bindings:
                bindings[ns] = session.scalar(select(func.network_control.runtime_contract(ns)))
            binding = bindings[ns]
            allowed = scope_restriction(binding['binding'], ipv4, port, binding.get('monitoring_scope')) is None
            authorized = (False if not allowed else None if targets is None else
                          targets.get(UUID(value['id'])) == (ns, ipv4, port))
            if allowed and portal and authorized is not True:
                authorized = exact_target(session,uuid(value['resource_id']),uuid(value['identifier_id']),ns,ipv4,port)
            items.append(dict(value, resource_name=name, check_type='tcp', authorized=authorized))
        recent = availability_events(session, scope, {'page': 1, 'per_page': 20})
        service = service_status(session)
    return jsonify(items=items, total=summary['total'], summary=summary, service=service, events=recent, **query)


def availability_events(session, scope, query, *, kind=None, count=False):
    checks, transitions, versions = (model.__table__ for model in (Check, Transition, CheckVersion))
    source = checks.join(Resource, Resource.id == checks.c.resource_id).join(
        transitions, transitions.c.check_id == checks.c.id,
    ).join(versions, (versions.c.check_id == transitions.c.check_id) & (versions.c.revision == transitions.c.revision))
    outage = transitions.c.after_state == 'down'
    recovery = transitions.c.before_state == 'down'
    where = [scope, {'outage': outage, 'recovery': recovery}.get(kind, outage | recovery)]
    stamp = transitions.c.occurred_at
    if 'from' in query:
        where.append(stamp >= query['from'])
    if 'to' in query:
        where.append(stamp < query['to'])
    rows = session.execute(select(
        transitions.c.id, transitions.c.check_id, stamp, transitions.c.before_state,
        transitions.c.after_state, checks.c.resource_id, Resource.display_name.label('resource_name'),
        func.host(versions.c.target_ipv4).label('ipv4'), versions.c.port,
    ).select_from(source).where(*where).order_by(stamp.desc(), transitions.c.id.desc())
        .offset((query['page']-1)*query['per_page']).limit(query['per_page'])).mappings()
    events = [dict(event, occurred_at=event['occurred_at'].isoformat()) for event in rows]
    if count:
        return events, session.scalar(select(func.count()).select_from(source).where(*where))
    return events


def problem_kind(view, service):
    freshness = view['freshness']
    if freshness == 'stale':
        return 'stale'
    if freshness == 'never_observed':
        return 'no_results' if view['last_result'] is None else 'no_evidence'
    if freshness == 'clock_uncertain':
        return 'clock_uncertain'
    if (service['state'] == 'leader_present' and not service['network_paused']
            and view['operational_condition'] == 'ready' and view['confirmed_state'] == 'down'):
        return 'outage'
    return None


@bp.get('/api/v1/monitoring/alerts')
def alerts():
    deps, _, scope = caller()
    query = paging(True, extra=('resource_id', 'kind'))
    kind = request.args.get('kind')
    if kind not in (None, 'outage', 'recovery'):
        raise Problem(400, 'invalid_request')
    checks = Check.__table__
    source = checks.join(Resource, Resource.id == checks.c.resource_id)
    selected = scope
    if 'resource_id' in request.args:
        selected = scope & (Resource.id == uuid(request.args['resource_id']))
    with deps.open_session() as session, session.begin():
        readonly(session)
        service = service_status(session)
        resources = session.execute(select(Resource.id, Resource.display_name).select_from(source)
                                    .where(scope).distinct().order_by(Resource.display_name, Resource.id)).mappings()
        choices = [dict(row) for row in resources]
        views = session.execute(select(Resource.display_name, func.monitoring.check_view(checks.c.id))
                                .select_from(source).where(selected, checks.c.enabled)
                                .order_by(Resource.display_name, checks.c.id))
        problems = []
        for name, value in views:
            reason = problem_kind(value, service)
            if reason:
                problems.append(dict(check_id=value['id'], resource_id=value['resource_id'], resource_name=name,
                                     ipv4=value['ipv4'], port=value['port'], kind=reason,
                                     last_observation_at=value['last_observation_at']))
        events, total = availability_events(session, selected, query, kind=kind, count=True)
    return jsonify(service=service, resources=choices, problems=problems, events=events, total=total,
                   page=query['page'], per_page=query['per_page'])


def target_identifier(session, resource, identifier):
    i = session.scalar(select(ResourceIdentifier).where(
        ResourceIdentifier.id==identifier, ResourceIdentifier.resource_id==resource.id,
        ResourceIdentifier.identifier_type.in_(('ipv4','IPv4')),
        ResourceIdentifier.valid_until.is_(None), ResourceIdentifier.valid_from<=func.statement_timestamp()))
    if (i is None or not i.namespace or resource.administrative_state!='active'
            or resource.archived_at is not None):
        raise Problem(409,'invalid_target')
    return i


def scope_restriction(binding, address, port, network_ports=None):
    if network_ports is not None:
        if not any(ipaddress.IPv4Address(address) in n for n in PRIVATE_NETWORKS):
            return 'network'
        matching = [ports for network, ports in network_ports.items() if address_allowed({'networks':[network]},address)]
        if not matching:
            return 'network'
        return None if any(port in ports for ports in matching) else 'port'
    if not isinstance(binding,dict):
        return 'namespace'
    if not any(ipaddress.IPv4Address(address) in n for n in PRIVATE_NETWORKS) or not address_allowed(binding,address):
        return 'network'
    if port not in binding['ports']:
        return 'port'
    return None


def authorize_exact_target(session, actor, rid, identifier, namespace, address, port):
    session.execute(text("""SELECT network_control.authorize_monitoring_target(
        :actor,:rid,:identifier,:ns,CAST(:ip AS inet),:port)"""),
        dict(actor=actor,rid=rid,identifier=identifier,ns=namespace,ip=address,port=port))


def check_command(session, rid, cid, actor, key, action, data, expected=None):
    return session.scalar(text('SELECT monitoring.http_command(:rid,:cid,:actor,:key,:action,CAST(:body AS jsonb),:expected)'),
                          dict(rid=rid,cid=cid,actor=actor,key=key,action=action,body=json.dumps(data),expected=expected))


def lock_check_configuration(session, resource_id):
    # Serialize portal writes for a resource, including retries with fresh keys.
    session.execute(text("SELECT pg_advisory_xact_lock(hashtextextended(:resource,0))"),
                    {'resource':'monitoring.configuration/'+str(resource_id)})


@bp.post(PREFIX+'/add')
def add_check(resource_id):
    """The ordinary SQL commands share one COMMIT, including exact authorization."""
    deps, identity, scope = caller(write=True)
    data = body('add')
    activate = data.pop('activate')
    authorize_port = data.pop('authorize_port', False)
    extend_scope = current_app.config.get('MONITORING_SCOPE_APPLY')
    if authorize_port:
        if 'security_admin' not in current_app.extensions['security'].authenticated().roles:
            raise Problem(403, 'forbidden')
        if extend_scope is None:
            raise Problem(503, 'monitoring_scope_apply_unavailable')
    if activate:
        caller(write=True, operator=True)
        if current_app.config.get('NETWORK_ADMISSIONS_BLOCKED'):
            raise Problem(503,'monitoring_unavailable')
    if request.args or 'If-Match' in request.headers:
        raise Problem(400,'invalid_request')
    rid, identifier = uuid(resource_id), uuid(data['identifier_id'])
    key, port = uuid(request.headers.get('Idempotency-Key')), data['port']
    with deps.open_session() as session, session.begin():
        parent(session,rid,scope)
        lock_check_configuration(session,rid)
        i = target_identifier(session,parent(session,rid,scope),identifier)
        namespace, address = i.namespace, str(ipaddress.IPv4Address(i.normalized_value))
        if namespace != data['namespace']:
            raise Problem(409,'invalid_target')
        contract = session.scalar(select(func.network_control.runtime_contract(namespace)))
        monitor_scope = contract.get('monitoring_scope')
        restriction = scope_restriction(contract['binding'], address, port, monitor_scope)
        if restriction and not (restriction == 'port' and authorize_port and monitor_scope is not None):
            raise Problem(409, 'target_outside_scope')
        c, v = Check.__table__.c, CheckVersion.__table__.c
        matches = session.execute(select(c.id,c.row_version,c.enabled,v.identifier_id,v.interval_seconds,v.timeout_ms)
            .where(c.resource_id==rid,v.check_id==c.id,v.revision==c.current_revision,
                   v.namespace==namespace,func.host(v.target_ipv4)==address,v.port==port).limit(2)).all()
        desired = (identifier,data.get('interval_seconds',60),data.get('timeout_ms',3000))
        if len(matches)>1 or (matches and tuple(matches[0][3:])!=desired):
            raise Problem(409,'check_already_configured')
        existing = matches[0] if matches else None
        if activate:
            legacy = existing and (current_app.config.get('MONITORING_TARGETS') or {}).get(existing.id) == (namespace,address,port)
            if not legacy:
                if not portal_targets(session):
                    raise Problem(503,'target_authorization_unavailable')
                if authorize_port:
                    if contract['paused']:
                        raise Problem(409, 'target_authorization_paused')
                    # The policy helper commits independently using the controller lock.
                    # Ordinary check authorization and activation still run afterwards.
                    error = extend_scope(actor=str(identity.actor_id), resource=str(rid), identifier=str(identifier),
                                         namespace=namespace, ipv4=address, port=port)
                    if error:
                        status = (403 if error == 'forbidden' else 409 if error in {
                            'target_outside_scope', 'target_authorization_paused', 'invalid_target', 'identifier_closed',
                        } else 503)
                        raise Problem(status, error)
                authorize_exact_target(session,identity.actor_id,rid,identifier,namespace,address,port)
        if existing:
            cid, version, enabled = existing[:3]
        else:
            saved = check_command(session,rid,None,identity.actor_id,uuid5(key,'create'),'create',data)
            cid, version, enabled = uuid(saved['id']), saved['row_version'], saved['enabled']
        if activate and not enabled:
            check_command(session,rid,cid,identity.actor_id,uuid5(key,'enable'),'enable',{},version)
        session.expire_all();parent(session,rid,scope)
        current = view(session,cid)
        if (current['identifier_id'],current['namespace'],current['ipv4'],current['port'],
                current['interval_seconds'],current['timeout_ms']) != (str(identifier),namespace,address,port,*desired[1:]):
            raise Problem(409,'check_already_configured')
    response = jsonify(current)
    response.status_code = 200 if existing else 201
    response.headers['ETag'] = etag(cid,current['row_version'])
    response.headers['Location'] = url_for('monitoring.detail',resource_id=rid,check_id=cid)
    return response


@bp.route(PREFIX+'/target-authorization', methods=['GET', 'POST'])
def target_authorization(resource_id):
    writing = request.method == 'POST'
    deps, identity, scope = caller(write=writing, operator=writing)
    rid = uuid(resource_id)
    if writing:
        if request.args:
            raise Problem(400,'invalid_request')
        data = body('target')
        identifier_id, port = uuid(data['identifier_id']), data['port']
    else:
        if set(request.args) != {'identifier_id','port'} or len(list(request.args.items(multi=True))) != 2:
            raise Problem(400,'invalid_request')
        identifier_id = uuid(request.args['identifier_id'])
        raw = request.args['port']
        if not re.fullmatch('[1-9][0-9]{0,4}', raw) or int(raw) > 65535:
            raise Problem(400,'invalid_request')
        port = int(raw)
    with deps.open_session() as session, session.begin():
        if not writing:
            readonly(session)
        i = target_identifier(session,parent(session,rid,scope),identifier_id)
        address = str(ipaddress.IPv4Address(i.normalized_value))
        namespace = i.namespace
        portal = portal_targets(session)
        contract = session.scalar(select(func.network_control.runtime_contract(namespace)))
        binding = contract['binding']
        monitor_scope = contract.get('monitoring_scope')
        restriction = scope_restriction(binding, address, port, monitor_scope)
        user = current_app.extensions['security'].authenticated()
        can_extend = (not writing and portal and restriction == 'port' and monitor_scope is not None
                      and current_app.config.get('MONITORING_SCOPE_APPLY') is not None
                      and {'security_admin', 'inventory_editor', 'monitoring_editor', 'monitoring_operator'} <= user.roles)
        state = 'unavailable'
        if can_extend:
            state = 'paused' if contract['paused'] else 'port_authorization_required'
        elif restriction:
            state = 'outside_scope'
        elif portal and contract['paused']:
            state = 'paused'
        elif portal:
            state = 'authorized' if exact_target(session,rid,i.id,i.namespace,address,port) else 'authorization_required'
        if writing:
            if not portal:
                raise Problem(503,'target_authorization_unavailable')
            if restriction:
                raise Problem(409,'target_outside_scope')
            if contract['paused']:
                raise Problem(409,'target_authorization_paused')
            authorize_exact_target(session,identity.actor_id,rid,i.id,namespace,address,port)
            session.expire_all();parent(session,rid,scope)
            state = 'authorized'
    result = dict(state=state, ipv4=address, namespace=namespace, port=port)
    if restriction:
        result['reason'] = restriction
    response = jsonify(result)
    response.headers['Cache-Control'] = 'no-store'
    return response


@bp.get(PREFIX)
def collection(resource_id):
    deps,_,scope=caller();rid=uuid(resource_id);query=paging()
    with deps.open_session() as session:
        with session.begin():
            readonly(session);parent(session,rid,scope)
            c=Check.__table__.c;where=c.resource_id==rid
            total=session.scalar(select(func.count()).select_from(Check.__table__).where(where))
            ids=session.scalars(select(c.id).where(where).order_by(c.created_at.desc(),c.id.desc()).offset((query['page']-1)*query['per_page']).limit(query['per_page'])).all()
            items=[view(session,cid) for cid in ids]
            service=service_status(session)
    return jsonify(items=items,total=total,service=service,**query)


@bp.get(PREFIX+'/<check_id>')
@bp.get(PREFIX+'/<check_id>/state',endpoint='state')
def detail(resource_id,check_id):
    deps,_,scope=caller();rid,cid=uuid(resource_id),uuid(check_id)
    if request.args:raise Problem(400,'invalid_request')
    with deps.open_session() as session:
        with session.begin():
            readonly(session);parent(session,rid,scope);check_parent(session,rid,cid)
            payload=view(session,cid)
    response=jsonify(payload);response.headers['ETag']=etag(cid,payload['row_version']);return response


@bp.get(PREFIX+'/<check_id>/results')
@bp.get(PREFIX+'/<check_id>/transitions')
def history(resource_id,check_id):
    deps,_,scope=caller();rid,cid=uuid(resource_id),uuid(check_id);query=paging(True)
    table=Result.__table__ if request.path.endswith('/results') else Transition.__table__
    stamp=table.c.completed_at if table is Result.__table__ else table.c.occurred_at
    with deps.open_session() as session:
        with session.begin():
            readonly(session);parent(session,rid,scope);check_parent(session,rid,cid)
            where=[table.c.check_id==cid]
            if 'from' in query:where.append(stamp>=query['from'])
            if 'to' in query:where.append(stamp<query['to'])
            total=session.scalar(select(func.count()).select_from(table).where(*where))
            v=CheckVersion.__table__
            history_source=table.join(v,(v.c.check_id==table.c.check_id)&(v.c.revision==table.c.revision))
            rows=session.execute(select(table,v.c.namespace,func.host(v.c.target_ipv4).label('ipv4'),v.c.port).select_from(history_source).where(*where).order_by(stamp.desc(),table.c.id.desc()).offset((query['page']-1)*query['per_page']).limit(query['per_page'])).mappings().all()
            items=[{k:(v.isoformat() if isinstance(v,datetime) else v) for k,v in row.items()} for row in rows]
    return jsonify(items=items,total=total,page=query['page'],per_page=query['per_page'])


@bp.post(PREFIX)
@bp.patch(PREFIX+'/<check_id>')
@bp.post(PREFIX+'/<check_id>/enable')
@bp.post(PREFIX+'/<check_id>/disable')
def mutate(resource_id,check_id=None):
    action=('create' if check_id is None else 'patch' if request.method=='PATCH' else request.path.rsplit('/',1)[1])
    deps,identity,scope=caller(True,action in ('enable','disable'));rid=uuid(resource_id);cid=uuid(check_id) if check_id else None
    if request.args:raise Problem(400,'invalid_request')
    if action=='enable' and current_app.config.get('NETWORK_ADMISSIONS_BLOCKED'):raise Problem(503,'monitoring_unavailable')
    data=body(action);key=uuid(request.headers.get('Idempotency-Key'))
    expected=None
    if cid:
        match=re.fullmatch(r'"mon-check:'+str(cid)+r':([1-9][0-9]{0,18})"',request.headers.get('If-Match',''))
        if not match:raise Problem(400,'invalid_version')
        expected=int(match[1])
        if expected>9223372036854775807:raise Problem(400,'invalid_version')
    elif 'If-Match' in request.headers:raise Problem(400,'invalid_version')
    with deps.open_session() as session:
        with session.begin():
            parent(session,rid,scope)
            lock_check_configuration(session,rid)
            if cid:check_parent(session,rid,cid)
            payload=check_command(session,rid,cid,identity.actor_id,key,action,data,expected)
            # Functions hold the resource lock in canonical barrier/resource order.
            session.expire_all();parent(session,rid,scope)
            portal = portal_targets(session) if action != 'disable' else False
            if action in ('create','patch') or action=='enable' and portal:
                configured_target_allowed(session,uuid(payload['id']),portal)
    response=jsonify(payload);response.status_code=201 if action=='create' else 200
    response.headers['ETag']=etag(payload['id'],payload['row_version'])
    response.headers['Location']=url_for('monitoring.detail',resource_id=rid,check_id=payload['id'])
    return response
