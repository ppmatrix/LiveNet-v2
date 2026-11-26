"""Read-only service information for the portal administrator."""
import re

from flask import Blueprint, current_app, jsonify, request
from sqlalchemy import func, select
from sqlalchemy.exc import SQLAlchemyError

from app.inventory.models import Resource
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
