"""Inventory operations. The caller owns the session and transaction."""

from datetime import datetime, timezone
from uuid import uuid4

from sqlalchemy import func, or_, select
from sqlalchemy.sql.elements import ColumnElement

from app.audit.service import record_audit_event
from app.inventory.images import IMAGE_ATTRIBUTE
from app.inventory.models import Resource, ResourceRelation
from app.inventory.schemas import (
    LINK_ATTRIBUTE, MANUAL_HOSTING_TYPES, InventoryValidationError, validate_resource_link,
)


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


def _active_relation(now):
    relation = ResourceRelation
    return (
        relation.valid_from <= now,
        or_(relation.valid_until.is_(None), relation.valid_until > now),
    )


def inventory_map(session, scope):
    # Use one snapshot of the caller's scope for the tree and its unlinked resources.
    visible = _scoped_query(scope).with_only_columns(
        Resource.id, Resource.display_name, Resource.resource_type,
        Resource.attributes["manual_power"].as_string().label("manual_power"),
        Resource.attributes.has_key(IMAGE_ATTRIBUTE).label("has_image"),
        Resource.attributes[LINK_ATTRIBUTE].as_string().label("link"),
    ).cte("map_resources")
    relation = ResourceRelation
    links = (
        select(relation.source_resource_id, relation.target_resource_id, relation.relation_type,
               visible.c.resource_type.label("target_type"))
        .join(visible, visible.c.id == relation.target_resource_id)
        .where(
            relation.relation_type.in_(("hosts", "member_of", "connected_to")),
            *_active_relation(func.statement_timestamp()),
        ).distinct()
        .subquery()
    )
    rows = session.execute(
        select(visible.c.id, visible.c.display_name, visible.c.resource_type, visible.c.manual_power,
               visible.c.has_image, visible.c.link, links.c.target_resource_id, links.c.target_type, links.c.relation_type)
        .outerjoin(links, links.c.source_resource_id == visible.c.id)
        .order_by(visible.c.display_name, visible.c.id, links.c.target_resource_id, links.c.relation_type)
    )
    resources, edges = {}, {}
    for resource_id, name, resource_type, manual_power, has_image, link, target_id, target_type, kind in rows:
        source = str(resource_id)
        if source not in resources:
            resources[source] = dict(id=source, display_name=name, resource_type=resource_type, manual_power=manual_power)
            if has_image:
                resources[source]["has_image"] = True
            if link is not None and resource_type in MANUAL_HOSTING_TYPES:
                try:
                    resources[source]["link"] = validate_resource_link(link)
                except InventoryValidationError:
                    # Legacy attributes can predate validation of portal links.
                    pass
        if target_id is None:
            continue
        target = str(target_id)
        if kind == "hosts":
            parent, child = source, target
        elif kind == "member_of" and target_type == "cluster":
            parent, child = target, source
        elif kind == "connected_to" and (resource_type == "network") != (target_type == "network"):
            # A network link is shown under its network endpoint in either stored direction.
            parent, child = (source, target) if resource_type == "network" else (target, source)
        else:
            continue
        edges[parent, child, kind] = dict(parent_id=parent, child_id=child, relation_type=kind)
    return dict(resources=list(resources.values()), edges=list(edges.values()))


def list_hosts(session, scope, resource_id, *, now=None):
    relation = ResourceRelation
    # Keep the target scope independent of the outer query's hosting resource.
    target_visible = (
        select(Resource.id).where(scope, Resource.id == resource_id)
        .correlate(None).exists()
    )
    if now is None:
        now = func.statement_timestamp()
    hosts = (
        _scoped_query(scope).add_columns(relation.source_type)
        .join(relation, relation.source_resource_id == Resource.id)
        .where(
            target_visible,
            relation.target_resource_id == resource_id,
            relation.relation_type == "hosts",
            *_active_relation(now),
        )
        .order_by(Resource.display_name, Resource.id)
    )
    by_host = {}
    for host, source in session.execute(hosts):
        _, sources = by_host.setdefault(host.id, (host, set()))
        sources.add(source)
    return list(by_host.values())


def create_resource(session, data, identity):
    now = datetime.now(timezone.utc)
    resource = Resource(
        id=uuid4(), resource_type=data["resource_type"],
        display_name=data["display_name"], description=data["description"],
        attributes={k: v for k, v in data["attributes"].items() if v is not None}, administrative_state=data.get("administrative_state", "active"),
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
    attributes = dict(resource.attributes)
    changed_details = []
    for key, value in data.get("attributes", {}).items():
        if attributes.get(key) != value:
            changed_details.append({IMAGE_ATTRIBUTE: "image", LINK_ATTRIBUTE: "link"}.get(key, key))
        if value is None:
            attributes.pop(key, None)
        else:
            attributes[key] = value
    if attributes != resource.attributes:
        resource.attributes = attributes
    resource.updated_at = datetime.now(timezone.utc)
    changes = {"before": before, "after": {key: data[key] for key in fields}}
    if changed_details:
        changes["edited_details"] = changed_details
    # Resource's existing version_id_col makes flush perform a version-checked
    # UPDATE and increment row_version. StaleDataError aborts a concurrent write.
    record_audit_event(session, actor_type=identity.actor_type, actor_id=identity.actor_id,
        action="inventory.resource.updated", entity_type="inventory.resource",
        entity_id=resource.id, outcome="success",
        changes=changes)
    session.flush()
    return resource
