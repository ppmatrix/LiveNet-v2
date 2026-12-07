"""M1.1 HTTP API. Disabled for real use until identity/RBAC is integrated.

Dependencies are installed by trusted Python application setup, not by clients
or environment flags. Denied requests never initialize a database engine.

GET /resources accepts page (default 1), per_page (default 50, maximum 100),
resource_type, administrative_state and an exact name filter. It returns items/total/page/per_page.
GET /resources/<id> hides nonexistent and unauthorized rows behind the same 404.
POST /resources returns the resource and Location after resource + audit commit.
PATCH /resources/<id> accepts editable fields and row_version, plus optional
hosted_on for services and containers, in JSON or with a multipart image update. A stale
version returns 409. Archive/unarchive is excluded. Editing requires a SQL scope.
Input errors use 400/415, missing identity 401, denied permission 403, and internal
failures a sanitized 500. No mutation retry or idempotent POST is implemented;
a lost commit response requires reconciliation, not blind client repetition.
"""

from base64 import b64decode
from threading import Lock

from flask import Blueprint, Response, current_app, jsonify, request, url_for
from sqlalchemy import and_, select
from sqlalchemy.sql.elements import ColumnElement
from sqlalchemy.orm.exc import StaleDataError
from werkzeug.exceptions import HTTPException

from app.core.database import create_database_engine, create_session_factory
from app.security.errors import SecurityError
from app.inventory.access import DenyInventoryAccess, InventoryIdentity
from app.inventory import hosting, network_links, service
from app.inventory.images import IMAGE_ATTRIBUTE, MAX_UPLOAD_BYTES, InvalidImage, encode_image
from app.inventory.models import Resource
from app.inventory.schemas import (
    MANUAL_HOSTING_TYPES, InventoryValidationError, serialize_resource, validate_creation,
    validate_query, validate_resource_id, validate_update,
)


inventory_bp = Blueprint("inventory", __name__)


@inventory_bp.errorhandler(service.ResourceConflict)
@inventory_bp.errorhandler(StaleDataError)
def handle_version_conflict(error):
    return _error(409, "version_conflict", "O recurso foi alterado. Consulte a versão atual antes de guardar.")


@inventory_bp.errorhandler(service.ArchivedResource)
def handle_archived_resource(error):
    return _error(409, "resource_archived", "Não é permitida a edição de recursos arquivados.")


@inventory_bp.errorhandler(hosting.HostingConflict)
def handle_hosting_conflict(error):
    return _error(409, "hosting_conflict", "O alojamento atual não pode ser alterado neste formulário.")


@inventory_bp.errorhandler(hosting.HostingCycle)
def handle_hosting_cycle(error):
    return _error(400, "hosting_cycle", "Este alojamento criaria um ciclo no Inventário.")


@inventory_bp.errorhandler(hosting.InvalidHost)
def handle_invalid_host(error):
    return _error(400, "invalid_host", "Selecione um host físico ou uma VM ativos e visíveis.")


class InventoryDependencies:
    def __init__(self, access=None, session_factory=None, identifier_closer=None):
        self.access = access if access is not None else DenyInventoryAccess()
        self.identifier_closer = identifier_closer
        self._session_factory = session_factory
        self._lock = Lock()

    def open_session(self):
        with self._lock:
            if self._session_factory is None:
                engine = create_database_engine()
                self._session_factory = create_session_factory(engine)
        return self._session_factory()


class InventoryHTTPError(Exception):
    def __init__(self, status, code, message):
        self.status, self.code, self.message = status, code, message


def _error(status, code, message):
    return jsonify(error={"code": code, "message": message}), status


@inventory_bp.errorhandler(InventoryHTTPError)
def handle_api_error(error):
    return _error(error.status, error.code, error.message)


@inventory_bp.errorhandler(InventoryValidationError)
def handle_validation_error(error):
    return _error(400, "invalid_request", str(error))


@inventory_bp.errorhandler(Exception)
def handle_unexpected_error(error):
    if isinstance(error, SecurityError):
        return _error(error.code, error.error_code, error.description)
    if isinstance(error, HTTPException):
        response = error.get_response()
        response.data = current_app.json.dumps({"error": {
            "code": "invalid_request", "message": "Pedido inválido.",
        }})
        response.content_type = "application/json"
        return response
    current_app.logger.error("Inventory operation failed")
    return _error(500, "internal_error", "Não foi possível concluir a operação.")


@inventory_bp.app_errorhandler(HTTPException)
def handle_inventory_routing_error(error):
    # Flask resolves 404/405 before selecting a blueprint. Keep other domains'
    # existing HTTP contracts while returning JSON for inventory routing errors.
    prefix = "/api/v1/inventory"
    if request.path == prefix or request.path.startswith(prefix + "/"):
        return handle_unexpected_error(error)
    return error


def _caller():
    dependencies = current_app.extensions["inventory"]
    identity = dependencies.access.resolve_identity()
    if identity is None:
        raise InventoryHTTPError(401, "unauthenticated", "Autenticação necessária.")
    if not isinstance(identity, InventoryIdentity):
        raise RuntimeError("Invalid identity integration")
    return dependencies, identity


def _read_scope(dependencies, identity):
    scope = dependencies.access.read_scope(identity)
    if scope is None:
        raise InventoryHTTPError(403, "forbidden", "Operação não permitida.")
    if not isinstance(scope, ColumnElement):
        raise RuntimeError("Invalid scope integration")
    return scope


def _update_scope(dependencies, identity):
    scope = dependencies.access.update_scope(identity)
    if scope is None:
        raise InventoryHTTPError(403, "forbidden", "Operação não permitida.")
    if not isinstance(scope, ColumnElement):
        raise RuntimeError("Invalid edit scope integration")
    return scope


@inventory_bp.get("/resources")
def list_resources():
    dependencies, identity = _caller()
    scope = _read_scope(dependencies, identity)
    query = validate_query(request.args)
    with dependencies.open_session() as session:
        with session.begin():
            items, total = service.list_resources(session, scope, **query)
            payload = {"items": [serialize_resource(item) for item in items],
                       "total": total, "page": query["page"], "per_page": query["per_page"]}
    return jsonify(payload)


@inventory_bp.get("/resources/<resource_id>")
def get_resource(resource_id):
    dependencies, identity = _caller()
    scope = _read_scope(dependencies, identity)
    identifier = validate_resource_id(resource_id)
    with dependencies.open_session() as session:
        with session.begin():
            resource = service.get_resource(session, scope, identifier)
            if resource is None:
                raise InventoryHTTPError(404, "not_found", "Recurso não encontrado.")
            payload = serialize_resource(resource)
    return jsonify(payload)


@inventory_bp.get("/resources/<resource_id>/image")
def get_resource_image(resource_id):
    dependencies, identity = _caller()
    scope = _read_scope(dependencies, identity)
    identifier = validate_resource_id(resource_id)
    with dependencies.open_session() as session, session.begin():
        image = session.scalar(select(Resource.attributes[IMAGE_ATTRIBUTE].as_string())
                               .where(scope, Resource.id == identifier))
    if not image:
        raise InventoryHTTPError(404, "not_found", "Resource image not found.")
    return Response(b64decode(image), mimetype="image/webp", headers={
        "Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff",
    })


@inventory_bp.get("/map")
def get_inventory_map():
    dependencies, identity = _caller()
    scope = _read_scope(dependencies, identity)
    with dependencies.open_session() as session, session.begin():
        payload = service.inventory_map(session, scope)
    return jsonify(payload)


@inventory_bp.route("/resources/<resource_id>/networks", methods=["GET", "PUT"])
def resource_networks(resource_id):
    dependencies, identity = _caller()
    read_scope = _read_scope(dependencies, identity)
    rid = validate_resource_id(resource_id)
    if request.method == 'PUT':
        write_scope = _update_scope(dependencies, identity)
        if not request.is_json:
            raise InventoryHTTPError(415, "unsupported_media_type", "É necessário application/json.")
        request.max_content_length = 4096
        data = request.get_json()
        if not isinstance(data, dict) or set(data)-{'network_id','replace_network_id'} or 'network_id' not in data:
            raise InventoryValidationError("Ligação à rede inválida.")
        network_id = validate_resource_id(data['network_id'])
        previous = validate_resource_id(data['replace_network_id']) if 'replace_network_id' in data else None
    with dependencies.open_session() as session, session.begin():
        if request.method == 'PUT':
            try:
                items = network_links.set_link(session,identity,read_scope,write_scope,rid,network_id,previous)
            except network_links.NetworkLinkError as error:
                raise InventoryHTTPError(error.status,error.code,error.message) from None
        else:
            if service.get_resource(session,read_scope,rid) is None:
                raise InventoryHTTPError(404,"not_found","Recurso não encontrado.")
            items = network_links.current_links(session,read_scope,rid)
    response = jsonify(items=items)
    response.headers['Cache-Control'] = 'no-store'
    return response


@inventory_bp.get("/resources/<resource_id>/hosts")
def list_resource_hosts(resource_id):
    dependencies, identity = _caller()
    scope = _read_scope(dependencies, identity)
    identifier = validate_resource_id(resource_id)
    with dependencies.open_session() as session:
        with session.begin():
            if service.get_resource(session, scope, identifier) is None:
                raise InventoryHTTPError(404, "not_found", "Recurso não encontrado.")
            items = [
                dict(serialize_resource(host), managed_by_proxmox="proxmox" in sources)
                for host, sources in service.list_hosts(session, scope, identifier)
            ]
    return jsonify(items=items)


@inventory_bp.get("/resources/<resource_id>/hosting")
def get_hosting_options(resource_id):
    dependencies, identity = _caller()
    scope = _read_scope(dependencies, identity)
    edit_scope = _update_scope(dependencies, identity)
    identifier = validate_resource_id(resource_id)
    with dependencies.open_session() as session, session.begin():
        resource = service.get_resource(session, and_(scope, edit_scope, Resource.resource_type.in_(MANUAL_HOSTING_TYPES)), identifier)
        if resource is None:
            raise InventoryHTTPError(404, "not_found", "Recurso não encontrado.")
        if resource.archived_at is not None or resource.administrative_state == "archived":
            raise service.ArchivedResource()
        current, options, editable = hosting.hosting_options(session, scope, identifier)
        return jsonify(current=[serialize_resource(host) for host in current],
                       options=[serialize_resource(host) for host in options], editable=editable)


@inventory_bp.get("/resources/<resource_id>/proxmox")
def get_proxmox_metrics(resource_id):
    from sqlalchemy import func, select

    from app.inventory.models import ResourceIdentifier
    from app.inventory.proxmox import Cluster, SOURCE, Unavailable, VM_IDENTIFIER
    from app.inventory.proxmox_import import active

    dependencies, identity = _caller()
    scope = _read_scope(dependencies, identity)
    identifier = validate_resource_id(resource_id)
    config = current_app.config.get("PROXMOX_CONFIG_FILE")
    payload = {"state": "not_configured"}
    try:
        with dependencies.open_session() as session, session.begin():
            resource = service.get_resource(session, scope, identifier)
            if resource is None:
                raise InventoryHTTPError(404, "not_found", "Recurso não encontrado.")
            cluster = Cluster.load(config) if config and resource.resource_type == "virtual_machine" else None
            binding = ResourceIdentifier
            bindings = session.execute(select(binding.namespace, binding.normalized_value).where(
                binding.resource_id == identifier, binding.identifier_type == VM_IDENTIFIER,
                binding.source_type == SOURCE, active(binding, func.statement_timestamp()),
            )).all() if cluster and cluster.cluster_id else []
        # Close the database transaction before waiting for the external service.
        if cluster:
            payload = cluster.read_metrics(identifier, bindings)
    except Unavailable:
        payload = {"state": "unavailable"}
    response = jsonify(payload)
    response.headers["Cache-Control"] = "no-store"
    return response


def _import_cluster():
    from app.inventory.proxmox import Cluster

    config = current_app.config.get("PROXMOX_CONFIG_FILE")
    cluster = Cluster.load(config) if config else None
    if cluster is None or cluster.cluster_id is None:
        raise InventoryHTTPError(503, "proxmox_not_configured", "Importação Proxmox por configurar.")
    return cluster


@inventory_bp.get("/proxmox/candidates")
def list_proxmox_candidates():
    from app.inventory.proxmox import Unavailable
    from app.inventory.proxmox_import import review_inventory

    dependencies, identity = _caller()
    scope = _read_scope(dependencies, identity)
    try:
        cluster = _import_cluster()
        upstream, templates = cluster.guest_inventory()
        topology = dict(cluster_id=cluster.cluster_id, nodes=cluster.nodes())
    except Unavailable:
        raise InventoryHTTPError(503, "proxmox_unavailable", "Não foi possível consultar o Proxmox.") from None
    with dependencies.open_session() as session, session.begin():
        items, missing = review_inventory(session, scope, cluster, upstream)
    response = jsonify(items=sorted(items, key=lambda item: item["vmid"]), topology=topology,
                       visibility=dict(known_missing=missing, templates_excluded=templates))
    response.headers["Cache-Control"] = "no-store"
    return response


@inventory_bp.post("/proxmox/approvals")
def approve_proxmox_candidates():
    from sqlalchemy import and_

    from app.inventory.proxmox import Unavailable, valid_node
    from app.inventory.proxmox_import import approve

    dependencies, identity = _caller()
    read_scope = _read_scope(dependencies, identity)
    edit_scope = dependencies.access.update_scope(identity)
    if not isinstance(edit_scope, ColumnElement) or dependencies.access.can_create(identity, {}) is not True:
        raise InventoryHTTPError(403, "forbidden", "Operação não permitida.")
    request.max_content_length = 16384
    payload = request.get_json()
    if not isinstance(payload, dict) or set(payload) - {"items", "topology"}:
        raise InventoryValidationError("Importação Proxmox inválida.")
    topology = _validate_proxmox_topology(payload["topology"], valid_node) if "topology" in payload else None
    items = payload.get("items")
    if not isinstance(items, list) or len(items) > 20 or not (items or topology):
        raise InventoryValidationError("Selecione até 20 candidatos ou aprove a topologia.")
    selection = [_validate_proxmox_guest(item) for item in items]
    if len({approval.candidate.vmid for approval in selection}) != len(selection):
        raise InventoryValidationError("Candidato Proxmox repetido.")
    try:
        cluster = _import_cluster()
        with dependencies.open_session() as session, session.begin():
            results, outcome = approve(
                session, dependencies.access, identity, and_(read_scope, edit_scope), cluster, selection, topology,
            )
    except Unavailable:
        raise InventoryHTTPError(503, "proxmox_unavailable", "Não foi possível consultar o Proxmox.") from None
    return jsonify(items=results, topology=outcome) if topology else jsonify(items=results)


def _validate_proxmox_guest(item):
    from app.inventory.proxmox import Candidate, valid_node, valid_vmid
    from app.inventory.proxmox_import import GuestApproval

    if (not isinstance(item, dict) or set(item) - {"vmid", "node", "name", "kind", "decision"}
            or not valid_vmid(item.get("vmid")) or not valid_node(item.get("node"))
            or not isinstance(item.get("name"), str) or not 1 <= len(item["name"]) <= 255
            or item.get("kind") not in ("qemu", "lxc")):
        raise InventoryValidationError("Candidato Proxmox inválido.")
    candidate = Candidate(item["vmid"], item["name"], item["node"], item["kind"])
    decision = item.get("decision")
    if (not isinstance(decision, dict) or set(decision) - {"mode", "resource_id", "replace_host_ids"}
            or decision.get("mode") not in ("associate", "create", "reuse")):
        raise InventoryValidationError("Confirme a associação ou criação do recurso.")
    mode = decision["mode"]
    resource = validate_resource_id(decision.get("resource_id")) if mode in ("associate", "reuse") else None
    hosts = decision.get("replace_host_ids", [])
    if (not isinstance(hosts, list) or len(hosts) > 20
            or (mode == "create" and ("resource_id" in decision or hosts))):
        raise InventoryValidationError("Confirmação de alojamento inválida.")
    return GuestApproval(candidate, mode, resource, frozenset(validate_resource_id(id_) for id_ in hosts))


def _validate_proxmox_topology(value, valid_node):
    if (not isinstance(value, dict)
            or set(value) - {"cluster_id", "nodes", "cluster_resource_id", "node_resource_ids", "network_resource_id"}
            or not isinstance(value.get("cluster_id"), str) or not 1 <= len(value["cluster_id"]) <= 63
            or not isinstance(value.get("nodes"), list) or not value["nodes"]
            or not all(map(valid_node, value["nodes"])) or len(set(value["nodes"])) != len(value["nodes"])):
        raise InventoryValidationError("Topologia Proxmox inválida.")
    nodes = value.get("node_resource_ids", {})
    if not isinstance(nodes, dict) or not nodes.keys() <= set(value["nodes"]):
        raise InventoryValidationError("Associação de nó Proxmox inválida.")
    parsed = dict(cluster_id=value["cluster_id"], nodes=sorted(value["nodes"]),
                  node_resource_ids={name: validate_resource_id(id_) for name, id_ in nodes.items()})
    for key in ("cluster_resource_id", "network_resource_id"):
        if key in value:
            parsed[key] = validate_resource_id(value[key])
    return parsed


@inventory_bp.post("/resources")
def create_resource():
    dependencies, identity = _caller()
    if not request.is_json:
        raise InventoryHTTPError(415, "unsupported_media_type", "É necessário application/json.")
    data = validate_creation(request.get_json())
    if dependencies.access.can_create(identity, data) is not True:
        raise InventoryHTTPError(403, "forbidden", "Operação não permitida.")
    with dependencies.open_session() as session:
        with session.begin():
            resource = service.create_resource(session, data, identity)
            payload = serialize_resource(resource)
    response = jsonify(payload)
    response.status_code = 201
    response.headers["Location"] = url_for("inventory.get_resource", resource_id=payload["id"])
    return response


@inventory_bp.patch("/resources/<resource_id>")
def update_resource(resource_id):
    dependencies, identity = _caller()
    scope = _update_scope(dependencies, identity)
    identifier = validate_resource_id(resource_id)
    if request.mimetype == "multipart/form-data":
        scope = and_(scope, _read_scope(dependencies, identity))
        data = _validate_image_update()
    elif request.is_json:
        data = validate_update(request.get_json())
    else:
        raise InventoryHTTPError(415, "unsupported_media_type", "Expected JSON or multipart form data.")
    edit_hosting = "hosted_on" in data
    if edit_hosting:
        read_scope = _read_scope(dependencies, identity)
        scope = and_(scope, read_scope, Resource.resource_type.in_(MANUAL_HOSTING_TYPES))
    with dependencies.open_session() as session:
        with session.begin():
            if edit_hosting:
                hosting.lock_hosting(session)
            resource = service.update_resource(session, scope, identifier, data, identity)
            if resource is None:
                raise InventoryHTTPError(404, "not_found", "Recurso não encontrado.")
            if edit_hosting:
                hosting.set_host(session, read_scope, identifier, data["hosted_on"], identity)
            payload = serialize_resource(resource)
    return jsonify(payload)


def _validate_image_update():
    request.max_content_length = MAX_UPLOAD_BYTES
    request.max_form_parts = 3
    if (set(request.form) - {"resource", "remove_image"} or set(request.files) - {"image"}
            or len(request.form.getlist("resource")) != 1
            or len(request.form.getlist("remove_image")) > 1
            or len(request.files.getlist("image")) > 1):
        raise InventoryValidationError("Invalid resource image request.")
    try:
        payload = current_app.json.loads(request.form["resource"])
    except ValueError:
        raise InventoryValidationError("Invalid resource data.") from None
    data = validate_update(payload)
    upload = request.files.get("image")
    remove = request.form.get("remove_image")
    if (upload is None and remove != "true") or (upload is not None and remove is not None):
        raise InventoryValidationError("Choose an image to upload or remove the current image.")
    try:
        data.setdefault("attributes", {})[IMAGE_ATTRIBUTE] = encode_image(upload) if upload is not None else None
    except InvalidImage as error:
        raise InventoryHTTPError(400, "invalid_image", str(error)) from None
    return data


# Register once at module import, before any Flask application is constructed.
from .identifier_routes import register as _register_identifiers
_register_identifiers(inventory_bp)
