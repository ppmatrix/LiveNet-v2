"""Authenticated discovery API. Disabled without administrator scope."""
from flask import Blueprint,current_app,jsonify,request
from werkzeug.exceptions import HTTPException
from app.inventory.routes import _caller,_read_scope,InventoryHTTPError
from app.inventory.schemas import InventoryValidationError,validate_resource_id,validate_query
from app.security.errors import SecurityError
from .service import Repository,Problem
from .policy import TargetError
from .worker import Worker
from .coordinator import Coordinator

bp=Blueprint('discovery',__name__)


@bp.errorhandler(Exception)
def failure(error):
    message='Não foi possível concluir o pedido de descoberta.'
    if isinstance(error, TargetError):
        status,code=400,error.code
        if code=='discovery_job_timeout_too_short':
            message='O prazo global é insuficiente para a rede inteira.'
    elif isinstance(error,Problem):status,code=error.status,error.code
    elif isinstance(error,InventoryHTTPError):status,code=error.status,error.code
    elif isinstance(error,SecurityError):status,code=error.code,error.error_code
    elif isinstance(error,(InventoryValidationError,ValueError)):status,code=400,'invalid_request'
    elif isinstance(error,HTTPException):status,code=error.code,'invalid_request'
    else:
        # A failed read/cancel/decision may be the first observable persistence
        # failure. Do not keep admitting or probing after that uncertainty.
        current_app.extensions['discovery']['coordinator'].block('persistence_uncertain')
        status,code=503,'discovery_unavailable'
    return jsonify(error=dict(code=code,message=message)),status


def access(write=False,enabled=True):
    dependencies,identity=_caller();scope=_read_scope(dependencies,identity)
    if write and dependencies.access.can_create(identity,{}) is not True:raise Problem(403,'forbidden')
    extension=current_app.extensions['discovery']
    if enabled and extension['policy'] is None:raise Problem(503,'discovery_not_configured')
    return extension,dependencies,identity,scope


@bp.get('/config')
def configuration():
    extension,*_=access(enabled=False);policy=extension['policy']
    response = jsonify(enabled=policy is not None,policy=policy.snapshot() if policy else None,
                       whole_network=policy.whole_network_budgets() if policy else {},
                       operational=extension['coordinator'].public())
    response.headers['Cache-Control'] = 'no-store'
    return response


@bp.get('/jobs')
def jobs():
    extension,*_=access()
    return jsonify(items=extension['repository'].jobs())


@bp.post('/jobs')
def start():
    extension,_,identity,_=access(write=True)
    request.max_content_length=16384
    payload=request.get_json()
    if not isinstance(payload,dict) or 'target' not in payload or set(payload)-{'target','ports','network'}:raise Problem(400,'invalid_request')
    if 'network' in payload and not isinstance(payload['network'], str):
        raise Problem(400, 'invalid_request')
    options={key:payload[key] for key in ('ports','network') if key in payload}
    return jsonify(extension['coordinator'].submit(payload['target'],identity,**options)),202


@bp.get('/jobs/<identifier>')
def job(identifier):
    extension,*_=access(enabled=False)
    return jsonify(extension['repository'].job(validate_resource_id(identifier)))


@bp.post('/jobs/<identifier>/cancel')
def cancel(identifier):
    extension,_,identity,_=access(write=True)
    return jsonify(extension['repository'].cancel(validate_resource_id(identifier),identity))


@bp.get('/candidates/<identifier>')
def candidate(identifier):
    extension,_,_,scope=access()
    return jsonify(extension['repository'].candidate(validate_resource_id(identifier),scope))


@bp.get('/resources/<identifier>/history')
def resource_history(identifier):
    # Reading existing history does not require enabling new network detection.
    extension,_,_,scope=access(enabled=False)
    if set(request.args)-{'page','per_page'}:raise Problem(400,'invalid_request')
    query=validate_query(request.args)
    return jsonify(extension['repository'].resource_history(validate_resource_id(identifier),scope,
        page=query['page'],per_page=query['per_page']))


@bp.post('/candidates/<identifier>/decision')
def decision(identifier):
    extension,dependencies,identity,scope=access(write=True)
    request.max_content_length=16384
    return jsonify(extension['repository'].decide(validate_resource_id(identifier),request.get_json(),identity,scope,dependencies.access.can_create))


def init_discovery(app,policy=None,leader_factory=None,network_probe=None,*,journal=None,mode="legacy",controller_factory=None):
    repository=Repository(app.extensions['inventory'].open_session)
    coordinator=Coordinator(repository,policy,journal)
    app.extensions['discovery']=dict(policy=policy,repository=repository,worker=None,coordinator=coordinator)
    app.register_blueprint(bp,url_prefix='/api/v1/discovery')
    if mode not in {'legacy','controlled','blocked'}:raise ValueError('Invalid Discovery mode')
    if mode=='blocked':
        coordinator.block('network_admissions_blocked')
        return
    if mode=='controlled':
        if policy is None or policy.network_namespace is None or leader_factory is None or controller_factory is None or journal is None:
            coordinator.block('network_control_required')
            return
        from .controlled import ControlledWorker
        worker=ControlledWorker(repository,policy,leader_factory,coordinator=coordinator,controller_factory=controller_factory)
    elif policy is not None and policy.network_namespace is not None:
        coordinator.block('network_control_required')
        return  # An explicit namespace never falls back to Worker.
    elif policy is not None and leader_factory is not None:
        worker=Worker(repository,policy,leader_factory,coordinator=coordinator,
                      **({'network_probe':network_probe} if network_probe else {}))
    else:
        coordinator.block('not_configured' if policy is None else 'leadership_unavailable')
        return
    app.extensions['discovery']['worker']=worker
    worker.start()
