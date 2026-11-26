"""Authenticated global role management for existing local users only."""
import json
import re
from uuid import UUID
from flask import Blueprint,current_app,jsonify,request
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from werkzeug.exceptions import HTTPException
from app.security.errors import SecurityError
from .roles import ADMIN_ROLE,ROLES

bp=Blueprint('rbac',__name__,url_prefix='/api/v1/admin/users')


def caller():
    runtime=current_app.extensions['security'];user=runtime.authenticated()
    if user is None:raise SecurityError(401,'unauthenticated','Autenticação necessária.')
    if ADMIN_ROLE not in user.roles:raise SecurityError(403,'forbidden','Operação não permitida.')
    return runtime,user


def target_uuid(value):
    try:
        identifier=UUID(value)
        if str(identifier)!=value:raise ValueError()
        return identifier
    except (ValueError,TypeError,AttributeError):raise SecurityError(400,'invalid_request','Pedido inválido.') from None


def response(value):
    result=jsonify(value);result.headers['ETag']='"rbac:'+value['user_id']+':'+value['revision']+'"';return result


@bp.errorhandler(Exception)
def failure(error):
    if isinstance(error,SecurityError):status,code=error.code,error.error_code
    elif isinstance(error,HTTPException):status,code=error.code,'invalid_request'
    elif isinstance(error,DBAPIError):
        message=getattr(getattr(error.orig,'diag',None),'message_primary','')
        known={'RBAC_FORBIDDEN':(403,'forbidden'),'RBAC_SELF_ELEVATION':(403,'self_elevation_forbidden'),
               'RBAC_LAST_ADMIN':(409,'last_administrator'),'RBAC_VERSION_CONFLICT':(409,'version_conflict'),
               'RBAC_INVALID_ROLE':(400,'invalid_role'),'RBAC_USER_NOT_FOUND':(404,'not_found')}
        status,code=known.get(message,(503,'rbac_unavailable'))
    else:status,code=503,'rbac_unavailable'
    return jsonify(error=dict(code=code,message='Não foi possível concluir a administração de papéis.')),status


@bp.get('/<user_id>/roles')
def read_roles(user_id):
    runtime,actor=caller();target=target_uuid(user_id)
    if request.args:raise SecurityError(400,'invalid_request','Pedido inválido.')
    with runtime.service(runtime.policy()).sessions() as session:
        with session.begin():
            session.execute(text('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY'))
            session.execute(text("SET LOCAL statement_timeout='5s'"))
            value=session.scalar(text('SELECT security.read_user_roles(:actor,:target)'),dict(actor=actor.id,target=target))
    return response(value)


@bp.put('/<user_id>/roles/<role>')
@bp.delete('/<user_id>/roles/<role>')
def change_role(user_id,role):
    runtime,actor=caller();target=target_uuid(user_id)
    if request.args or role not in ROLES:raise SecurityError(400,'invalid_role','Papel inválido.')
    request.max_content_length=1024
    raw=request.get_data()
    if raw:
        try:
            if request.mimetype!='application/json' or json.loads(raw)!={}:raise ValueError()
        except (ValueError,UnicodeError):raise SecurityError(400,'invalid_request','Pedido inválido.') from None
    match=re.fullmatch('"rbac:'+str(target)+':([0-9a-f]{64})"',request.headers.get('If-Match',''))
    if match is None:raise SecurityError(428,'version_required','É necessária a versão atual dos papéis.')
    with runtime.service(runtime.policy()).sessions() as session:
        with session.begin():
            session.execute(text("SET LOCAL statement_timeout='5s'"));session.execute(text("SET LOCAL lock_timeout='2s'"))
            value=session.scalar(text('SELECT security.change_user_role(:actor,:target,:role,:action,:expected)'),
                dict(actor=actor.id,target=target,role=role,action='grant' if request.method=='PUT' else 'revoke',expected=match[1]))
    return response(value)
