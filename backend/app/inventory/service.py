"""Inventory operations. The caller owns the session and transaction."""

from datetime import datetime, timezone
from uuid import uuid4

from sqlalchemy import func, or_, select
from sqlalchemy.orm import aliased
from sqlalchemy.sql.elements import ColumnElement

from app.audit.service import record_audit_event
from app.inventory.models import Resource, ResourceRelation


class ResourceConflict(Exception):
    pass


class ArchivedResource(Exception):
    pass


def _scoped_query(scope):
    if not isinstance(scope, ColumnElement):
        raise ValueError("Explicit SQL authorization scope required")
    return select(Resource).where(scope)


def list_resources(session, scope, *, page, per_page,
                   resource_type=None, administrative_state=None, name=None):
    query = _scoped_query(scope)
    if resource_type is not None:
        query = query.where(Resource.resource_type == resource_type)
    if administrative_state is not None:
        query = query.where(Resource.administrative_state == administrative_state)
    if name is not None:
        query = query.where(func.lower(Resource.display_name) == func.lower(name))
    total = session.scalar(select(func.count()).select_from(query.subquery()))
    items = session.scalars(
        query.order_by(Resource.created_at, Resource.id)
        .offset((page - 1) * per_page).limit(per_page)
    ).all()
    return items, total


def get_resource(session, scope, resource_id):
    return session.scalar(_scoped_query(scope).where(Resource.id == resource_id))


def _active_hosting(now):
    relation = ResourceRelation
    return (
        relation.relation_type == "hosts",
        relation.valid_from <= now,
        or_(relation.valid_until.is_(None), relation.valid_until > now),
    )


def hosting_map(session, scope):
    # Apply the same inventory scope to each end. No edge or isolated name
    # is revealed when either resource is outside the caller's scope.
    visible = _scoped_query(scope).with_only_columns(Resource.id)
    relation = ResourceRelation
    host, guest = aliased(Resource), aliased(Resource)
    rows = session.execute(
        select(host.id, host.display_name, host.resource_type, guest.id, guest.display_name, guest.resource_type)
        .select_from(relation)
        .join(host, host.id == relation.source_resource_id)
        .join(guest, guest.id == relation.target_resource_id)
        .where(host.id.in_(visible), guest.id.in_(visible), *_active_hosting(func.statement_timestamp()))
        .distinct()
        .order_by(host.display_name, host.id, guest.display_name, guest.id)
    )
    resources, edges = {}, []
    for host_id, host_name, host_type, guest_id, guest_name, guest_type in rows:
        source, target = str(host_id), str(guest_id)
        resources[source] = dict(id=source, display_name=host_name, resource_type=host_type)
        resources[target] = dict(id=target, display_name=guest_name, resource_type=guest_type)
        edges.append(dict(host_id=source, guest_id=target))
    return dict(resources=list(resources.values()), edges=edges)


def list_hosts(session, scope, resource_id):
    relation = ResourceRelation
    # Keep the target scope independent of the outer query's hosting resource.
    target_visible = (
        select(Resource.id).where(scope, Resource.id == resource_id)
        .correlate(None).exists()
    )
    now = func.statement_timestamp()
    hosts = (
        _scoped_query(scope)
        .join(relation, relation.source_resource_id == Resource.id)
        .where(
            target_visible,
            relation.target_resource_id == resource_id,
            *_active_hosting(now),
        )
        .order_by(Resource.display_name, Resource.id)
    )
    return session.scalars(hosts).unique().all()


def create_resource(session, data, identity):
    now = datetime.now(timezone.utc)
    resource = Resource(
        id=uuid4(), resource_type=data["resource_type"],
        display_name=data["display_name"], description=data["description"],
        attributes=dict(data["attributes"]), administrative_state=data.get("administrative_state", "active"),
        created_at=now, updated_at=now, archived_at=None, row_version=1,
    )
    session.add(resource)
    record_audit_event(
        session, actor_type=identity.actor_type, actor_id=identity.actor_id,
        action="inventory.resource.created", entity_type="inventory.resource",
        entity_id=resource.id, outcome="success",
        changes={"resource_type": resource.resource_type,
                 "display_name": resource.display_name,
                 "administrative_state": resource.administrative_state},
    )
    session.flush()
    return resource


def update_resource(session, scope, resource_id, data, identity):
    resource = get_resource(session, scope, resource_id)
    if resource is None:
        return None
    if resource.archived_at is not None or resource.administrative_state == "archived":
        raise ArchivedResource()
    if resource.row_version != data["row_version"]:
        raise ResourceConflict()
    fields = ("resource_type", "display_name", "description", "administrative_state")
    before = {key: getattr(resource, key) for key in fields}
    for key in fields:
        setattr(resource, key, data[key])
    resource.updated_at = datetime.now(timezone.utc)
    # Resource's existing version_id_col makes flush perform a version-checked
    # UPDATE and increment row_version. StaleDataError aborts a concurrent write.
    record_audit_event(session, actor_type=identity.actor_type, actor_id=identity.actor_id,
        action="inventory.resource.updated", entity_type="inventory.resource",
        entity_id=resource.id, outcome="success",
        changes={"before": before, "after": {key: data[key] for key in fields}})
    session.flush()
    return resource
