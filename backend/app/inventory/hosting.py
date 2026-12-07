"""Manual hosting uses the same temporal relations as Proxmox."""

from uuid import uuid4

from sqlalchemy import func, or_, select, text

from app.audit.service import record_audit_event
from app.inventory.models import Resource, ResourceRelation
from app.inventory.network_links import RELATION_WRITE_LOCK
from app.inventory.service import list_hosts


HOST_TYPES = ("physical_host", "virtual_machine")


class HostingConflict(Exception):
    pass


class HostingCycle(Exception):
    pass


class InvalidHost(Exception):
    pass


def lock_hosting(session):
    session.execute(text("SELECT pg_catalog.pg_advisory_xact_lock(:key)"), {"key": RELATION_WRITE_LOCK})


def _available_hosts(scope, resource_id):
    return select(Resource).where(
        scope, Resource.id != resource_id, Resource.resource_type.in_(HOST_TYPES),
        Resource.administrative_state == "active", Resource.archived_at.is_(None),
    )


def _current_or_scheduled(session, resource_id, now):
    relation = ResourceRelation
    return session.scalars(select(relation).where(
        relation.target_resource_id == resource_id, relation.relation_type == "hosts",
        or_(relation.valid_until.is_(None), relation.valid_until > now),
    )).all()


def _editable(rows, visible, now):
    return all(
        row.source_type == "manual" and row.valid_from < now and row.source_resource_id in visible
        for row in rows
    ) and len({row.source_resource_id for row in rows}) <= 1


def hosting_options(session, scope, resource_id):
    now = session.scalar(select(func.statement_timestamp()))
    current = [host for host, _ in list_hosts(session, scope, resource_id, now=now)]
    rows = _current_or_scheduled(session, resource_id, now)
    options = session.scalars(_available_hosts(scope, resource_id).order_by(Resource.display_name, Resource.id)).all()
    return current, options, _editable(rows, {host.id for host in current}, now)


def set_host(session, scope, resource_id, host_id, identity):
    # The caller holds the shared relation lock and has version-checked the resource.
    if host_id is not None:
        host = session.scalar(_available_hosts(scope, resource_id).where(Resource.id == host_id).with_for_update())
        if host is None:
            raise InvalidHost()

    now = session.scalar(select(func.clock_timestamp()))
    rows = _current_or_scheduled(session, resource_id, now)
    current = [host for host, _ in list_hosts(session, scope, resource_id, now=now)]
    if not _editable(rows, {host.id for host in current}, now):
        raise HostingConflict()
    if (rows[0].source_resource_id if rows else None) == host_id:
        return

    relation = ResourceRelation
    if host_id is not None:
        # Follow outgoing hosting edges, including future links. UNION also
        # terminates if older inventory data already contains a cycle.
        descendants = select(relation.target_resource_id.label("id")).where(
            relation.source_resource_id == resource_id, relation.relation_type == "hosts",
            or_(relation.valid_until.is_(None), relation.valid_until > now),
        ).cte("hosting_descendants", recursive=True)
        descendants = descendants.union(select(relation.target_resource_id).join(
            descendants, relation.source_resource_id == descendants.c.id,
        ).where(
            relation.relation_type == "hosts",
            or_(relation.valid_until.is_(None), relation.valid_until > now),
        ))
        if session.scalar(select(select(descendants.c.id).where(descendants.c.id == host_id).exists())):
            raise HostingCycle()

    for row in rows:
        row.valid_until = row.updated_at = now
    if host_id is not None:
        session.add(relation(
            id=uuid4(), source_resource_id=host_id, target_resource_id=resource_id,
            relation_type="hosts", source_type="manual", valid_from=now, created_at=now, updated_at=now,
            evidence={"method": "portal_confirmation", "approved_by": str(identity.actor_id)},
        ))
    record_audit_event(
        session, actor_type=identity.actor_type, actor_id=identity.actor_id,
        action="inventory.hosting.updated", entity_type="inventory.resource", entity_id=resource_id,
        outcome="success", changes={
            "host_id": str(host_id) if host_id else None,
            "closed_relation_ids": [str(row.id) for row in rows],
        },
    )
