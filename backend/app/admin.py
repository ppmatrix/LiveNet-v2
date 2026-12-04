"""Service information and Discovery configuration for the portal administrator."""
import json
import re

from flask import Blueprint, current_app, jsonify, request
from sqlalchemy import func, select, text
from sqlalchemy.exc import DBAPIError, SQLAlchemyError

from app.inventory.models import Resource
from app.discovery.policy import Policy
from app.monitoring.api import Problem, paging, readonly, service_status
from app.monitoring.models import Check
from app.security.errors import SecurityError
from app.security.rbac import caller


bp = Blueprint('administration', __name__, url_prefix='/api/v1/admin')
PUBLIC_VERSION = re.compile(r'(?:[0-9]{1,5}\.[0-9]{1,5}\.[0-9]{1,5}|[a-f0-9]{7,12})')


@bp.errorhandler(SecurityError)
def access_error(error):
    return jsonify(error=dict(code=error.error_code, message=error.description)), error.code


def check_configuration(session, query):
    checks = Check.__table__
    source = checks.join(Resource, Resource.id == checks.c.resource_id)
    total = session.scalar(select(func.count()).select_from(source))
    page = (select(checks.c.id, checks.c.created_at, Resource.display_name).select_from(source)
            .order_by(checks.c.created_at.desc(), checks.c.id.desc())
            .offset((query['page'] - 1) * query['per_page']).limit(query['per_page']).subquery())
    rows = session.execute(select(page.c.display_name, func.monitoring.check_view(page.c.id))
                           .order_by(page.c.created_at.desc(), page.c.id.desc()))
    fields = ('id', 'resource_id', 'ipv4', 'port', 'enabled', 'interval_seconds', 'timeout_ms')
    return dict(items=[dict(resource_name=name, **{key: value[key] for key in fields})
                       for name, value in rows], total=total, **query)


@bp.get('/operations')
def operations():
    caller()
    try:
        query = paging()
    except Problem as error:
        raise SecurityError(error.status, error.code, 'Pedido inválido.') from None

    config = current_app.config
    environment = config.get('DEPLOYMENT_ENVIRONMENT')
    version = config.get('DEPLOYMENT_VERSION')
    discovery = current_app.extensions.get('discovery', {})
    coordinator = discovery.get('coordinator')
    discovery_state = coordinator.public().get('state') if coordinator is not None else None
    mode = current_app.extensions.get('network_mode')

    monitoring = checks = None
    try:
        with current_app.extensions['inventory'].open_session() as session, session.begin():
            readonly(session)
            observed = service_status(session)
            configuration = check_configuration(session, query)
        monitoring, checks = observed, configuration
    except SQLAlchemyError:
        current_app.logger.warning('Monitoring service status unavailable')

    allowed = config.get('MONITORING_TARGETS')
    targets = None if allowed is None else [
        dict(check_id=str(check_id), namespace=namespace, ipv4=ipv4, port=port)
        for check_id, (namespace, ipv4, port) in sorted(allowed.items())
    ]
    response = jsonify(
        environment=environment if environment in ('DEV', 'STAGING', 'PROD') else None,
        version=version if isinstance(version, str) and PUBLIC_VERSION.fullmatch(version) else None,
        https='reachable' if request.is_secure else 'unknown',
        discovery=dict(
            state=discovery_state if discovery_state in ('STARTING', 'READY', 'BLOCKED') else 'UNKNOWN',
            mode=mode if mode in ('controlled', 'legacy', 'blocked') else None,
        ),
        monitoring=monitoring,
        checks=checks,
        monitoring_targets=targets,
    )
    response.headers['Cache-Control'] = 'no-store'
    return response


@bp.get('/monitoring-scope')
def monitoring_scope():
    caller()
    if set(request.args)-{'namespace'} or len(request.args.getlist('namespace'))>1:
        raise SecurityError(400,'invalid_request','Pedido inválido.')
    namespace = request.args.get('namespace')
    if namespace is None:
        policy = current_app.extensions['discovery']['coordinator'].policy
        namespace = policy.network_namespace if policy else None
    if namespace is not None and not re.fullmatch('[a-z0-9][a-z0-9._:-]{0,254}',namespace):
        raise SecurityError(400,'invalid_namespace','Namespace inválido.')
    try:
        with current_app.extensions['inventory'].open_session() as session, session.begin():
            readonly(session)
            contract = session.scalar(select(func.network_control.runtime_contract(namespace)))
            configured = contract['binding']
            binding = {key: configured[key] for key in ('networks','ports')} if isinstance(configured,dict) else None
    except SQLAlchemyError:
        raise SecurityError(503,'monitoring_unavailable','Âmbito do controlador por confirmar.') from None
    result = dict(namespace=namespace, binding=binding, paused=contract['paused'])
    if contract.get('monitoring_scope') is not None:
        result['network_ports'] = contract['monitoring_scope']
    response = jsonify(result)
    response.headers['Cache-Control'] = 'no-store'
    return response


@bp.get('/discovery-policy')
def discovery_policy():
    caller()
    extension = current_app.extensions['discovery']
    policy = extension['coordinator'].policy
    return jsonify(editable=extension.get('portal_policy', False), policy=policy.snapshot() if policy else None)


@bp.put('/discovery-policy')
def save_discovery_policy():
    _, actor = caller()
    extension = current_app.extensions['discovery']
    coordinator = extension['coordinator']
    if not extension.get('portal_policy'):
        raise SecurityError(503, 'discovery_policy_unavailable', 'A edição da política de Descoberta está indisponível.')
    request.max_content_length = 16384
    payload = request.get_json(silent=True)
    fields = {'network_ports', 'max_targets', 'concurrency', 'target_timeout', 'job_timeout', 'max_jobs'}
    with coordinator.lock:
        if coordinator.state != 'READY' or coordinator.stop.is_set() or coordinator.cancel.is_set():
            raise SecurityError(409, 'discovery_not_ready', 'Aguarde que a Descoberta esteja pronta.')
        if coordinator.active_attempt is not None:
            raise SecurityError(409, 'discovery_policy_busy', 'Aguarde que a execução de Descoberta termine.')
        try:
            if not isinstance(payload, dict) or set(payload) != fields or not isinstance(payload['network_ports'], dict):
                raise ValueError()
            per_network = payload['network_ports']
            ports = sorted({port for values in per_network.values() for port in Policy.from_ports(values)})
            policy = Policy.from_mapping(dict(payload, networks=list(per_network), ports=ports,
                                              network_namespace=coordinator.policy.network_namespace))
            if policy.concurrency > 3:
                raise ValueError()
        except (TypeError, ValueError):
            raise SecurityError(400, 'discovery_policy_invalid',
                'Reveja as redes IPv4 privadas, as portas e os limites. São permitidas até três ligações em paralelo.') from None
        try:
            with coordinator.repository.transaction() as session:
                coordinator.repository.ensure_lease(session, coordinator.lease)
                session.execute(text("SET LOCAL lock_timeout='3s'"))
                session.execute(text("SET LOCAL statement_timeout='5s'"))
                session.execute(text('SELECT network_control.save_discovery_policy(:actor,:ns,CAST(:policy AS jsonb))'),
                    {'actor': actor.id, 'ns': policy.network_namespace, 'policy': json.dumps(policy.snapshot())})
        except DBAPIError as error:
            reason = getattr(getattr(error.orig, 'diag', None), 'message_primary', '')
            if reason == 'DISCOVERY_POLICY_BUSY':
                raise SecurityError(409, 'discovery_policy_busy', 'Aguarde que as execuções e reservas da Descoberta terminem.') from None
            if reason == 'DISCOVERY_POLICY_FORBIDDEN':
                raise SecurityError(403, 'forbidden', 'Operação não permitida.') from None
            coordinator.block('persistence_uncertain')
            raise SecurityError(503, 'discovery_policy_unavailable', 'Não foi possível confirmar a configuração.') from None
        except Exception:
            coordinator.block('persistence_uncertain')
            raise SecurityError(503, 'discovery_policy_unavailable', 'Não foi possível confirmar a configuração.') from None
        # The old policy remains in effect until the commit is acknowledged.
        extension['policy'] = coordinator.policy = extension['worker'].policy = policy
    return jsonify(editable=True, policy=policy.snapshot())
