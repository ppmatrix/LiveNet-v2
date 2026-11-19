"""Resource-scoped Monitoring HTTP API; no worker, socket or scheduler imports."""
from datetime import datetime, timezone
import json
import re
from uuid import UUID

from flask import Blueprint, current_app, request, jsonify, url_for
from sqlalchemy import select, func, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.sql.elements import ColumnElement
from werkzeug.exceptions import HTTPException

from app.inventory.models import Resource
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


def paging(history=False):
    allowed={'page','per_page'}|({'from','to'} if history else set())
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
    allowed={'identifier_id','namespace','port','interval_seconds','timeout_ms'} if action in ('create','patch') else set()
    if set(data)-allowed or (action=='create' and not {'identifier_id','namespace','port'}<=set(data)) or (action=='patch' and not data):raise Problem(400,'invalid_request')
    if 'identifier_id' in data:uuid(data['identifier_id'])
    if 'namespace' in data and (not isinstance(data['namespace'],str) or re.fullmatch('[a-z0-9][a-z0-9._:-]{0,254}',data['namespace']) is None):raise Problem(400,'invalid_namespace')
    for key,lo,hi in (('port',1,65535),('interval_seconds',30,2147483647),('timeout_ms',1,10000)):
        if key in data and (type(data[key]) is not int or not lo<=data[key]<=hi):raise Problem(400,'invalid_request')
    return data


def view(session,cid):
    value=session.scalar(text('SELECT monitoring.check_view(:id)'),dict(id=cid))
    if value is None:raise Problem(404,'not_found')
    condition=value['operational_condition'];fresh=value['freshness']
    value['effective_state']=('disabled' if condition=='disabled' else 'blocked' if condition.startswith('blocked_')
        else 'unknown' if fresh=='clock_uncertain' else 'stale' if fresh=='stale' else value['confirmed_state'])
    return value


def etag(cid,version):return f'"mon-check:{cid}:{version}"'


def readonly(session):session.execute(text('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY'))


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
               'MON_IDENTIFIER_CLOSING':'identifier_closed','MON_INVALID_TARGET':'invalid_target',
               'MON_RESOURCE_ARCHIVED':'resource_archived','MON_TARGET_NOT_ALLOWED':'target_not_allowed',
               'MON_NOT_FOUND':'not_found'}
        if msg in known:code=known[msg];status=404 if code=='not_found' else 409
        elif state=='42501':status,code=403,'forbidden'
        elif state in ('23503','23514','22P02','22003'):status,code=409,'invalid_target'
        else:status,code=503,'monitoring_unavailable'
    else:status,code=503,'monitoring_unavailable'
    return jsonify(error=dict(code=code,message='Não foi possível concluir a operação de disponibilidade.')),status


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
    return jsonify(items=items,total=total,**query)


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
            if cid:check_parent(session,rid,cid)
            payload=session.scalar(text('SELECT monitoring.http_command(:rid,:cid,:actor,:key,:action,CAST(:body AS jsonb),:expected)'),
                                   dict(rid=rid,cid=cid,actor=identity.actor_id,key=key,action=action,body=json.dumps(data),expected=expected))
            # Functions hold the resource lock in canonical barrier/resource order.
            session.expire_all();parent(session,rid,scope)
    response=jsonify(payload);response.status_code=201 if action=='create' else 200
    response.headers['ETag']=etag(payload['id'],payload['row_version'])
    response.headers['Location']=url_for('monitoring.detail',resource_id=rid,check_id=payload['id'])
    return response
