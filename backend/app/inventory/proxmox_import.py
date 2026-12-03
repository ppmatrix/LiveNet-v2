"""Transactional approval of QEMU candidates from the configured cluster."""

from uuid import uuid4

from sqlalchemy import and_, func, or_, select, text

from app.audit.service import record_audit_event
from app.inventory import service
from app.inventory.models import Resource, ResourceIdentifier, ResourceRelation
from app.inventory.proxmox import CLUSTER_IDENTIFIER, NODE_IDENTIFIER, SOURCE, VM_IDENTIFIER


APPROVAL_LOCK = 701030118


class ImportConflict(Exception):
    def __init__(self, code, **details):
        self.code = code
        self.details = details


def active(model, now):
    return and_(model.valid_from <= now, or_(model.valid_until.is_(None), model.valid_until > now))


def _identifier(session, *, kind, key, cluster, now):
    identifier = ResourceIdentifier
    return session.scalars(select(identifier).where(
        identifier.identifier_type == kind, identifier.source_type == SOURCE,
        identifier.namespace == cluster, identifier.normalized_value == key, active(identifier, now),
    )).all()


def _bind(session, caller, identity, scope, cluster, kind, key, name, resource_type, explicit, now, *, require_active=False):
    matches = _identifier(session, kind=kind, key=key, cluster=cluster, now=now)
    if len(matches) > 1 or matches and explicit and matches[0].resource_id != explicit:
        raise ImportConflict("identity_conflict", subject=name)
    pinned = matches[0].resource_id if matches else explicit
    if pinned:
        resource = session.scalar(select(Resource).where(Resource.id == pinned, scope).with_for_update())
        if (resource is None or resource.resource_type != resource_type
                or resource.archived_at is not None or resource.administrative_state == "archived"
                or (require_active and resource.administrative_state != "active")):
            raise ImportConflict("resource_not_editable", subject=name)
    else:
        # A name collision is a prompt for an explicit UUID mapping, never an association.
        collision = session.scalar(select(Resource.id).where(
            Resource.resource_type == resource_type, func.lower(Resource.display_name) == func.lower(name),
            Resource.archived_at.is_(None), Resource.administrative_state != "archived",
        ).limit(1))
        if collision:
            raise ImportConflict("association_required", subject=name)
        data = dict(resource_type=resource_type, display_name=name, description=None, attributes={})
        if caller.can_create(identity, data) is not True:
            raise ImportConflict("resource_not_editable", subject=name)
        resource = service.create_resource(session, data, identity)

    previous = session.scalars(select(ResourceIdentifier.id).where(
        ResourceIdentifier.resource_id == resource.id,
        ResourceIdentifier.identifier_type.in_((VM_IDENTIFIER, NODE_IDENTIFIER, CLUSTER_IDENTIFIER)),
        active(ResourceIdentifier, now),
    )).all()
    if any(not matches or binding != matches[0].id for binding in previous):
        raise ImportConflict("identity_conflict", subject=name)
    if not matches:
        session.add(ResourceIdentifier(
            id=uuid4(), resource_id=resource.id, identifier_type=kind, identifier_value=key,
            normalized_value=key, namespace=cluster, source_type=SOURCE, source_instance=cluster,
            verification_status="verified", first_seen_at=now, last_seen_at=now, verified_at=now,
            valid_from=now, created_at=now, updated_at=now, evidence={"method": "cluster/resources"},
        ))
        # A later binding in the same approval must see this identity.
        session.flush()
    return resource, not matches


def _approve(session, caller, identity, scope, cluster, candidate):
    now = session.scalar(select(func.clock_timestamp()))
    vmid, node = candidate.vmid, candidate.node
    cluster_id = cluster.cluster_id
    vm, vm_new = _bind(session, caller, identity, scope, cluster_id, VM_IDENTIFIER, str(vmid),
                       candidate.name, "virtual_machine", cluster.existing_vms.get(vmid), now)
    host, host_new = _bind(session, caller, identity, scope, cluster_id, NODE_IDENTIFIER, node,
                           node, "physical_host", cluster.existing_nodes.get(node), now)
    relation = ResourceRelation
    # Include scheduled relations too. Approving the current node must not silently
    # conflict with a future manual hosting decision.
    relations = session.scalars(select(relation).where(
        relation.target_resource_id == vm.id, relation.relation_type == "hosts",
        or_(relation.valid_until.is_(None), relation.valid_until > now),
    ).with_for_update()).all()
    matching = False
    changed = False
    for row in relations:
        if row.source_resource_id == host.id and row.valid_from <= now:
            matching = True
        elif row.source_type != SOURCE or row.source_instance != cluster_id or row.valid_from >= now:
            raise ImportConflict("hosting_conflict")
        else:
            row.valid_until = row.updated_at = now
            changed = True
    if not matching:
        session.add(relation(
            id=uuid4(), source_resource_id=host.id, target_resource_id=vm.id,
            relation_type="hosts", source_type=SOURCE, source_instance=cluster_id,
            evidence={"method": "cluster/resources", "node": node, "vmid": vmid,
                      "approved_by": str(identity.actor_id), "observed_at": now.isoformat()},
            valid_from=now, created_at=now, updated_at=now,
        ))
    if vm_new or host_new or changed or not matching:
        record_audit_event(session, actor_type=identity.actor_type, actor_id=identity.actor_id,
            action="inventory.proxmox.approved", entity_type="inventory.resource", entity_id=vm.id,
            outcome="success", changes={"cluster": cluster_id, "vmid": vmid, "node": node})
    return dict(vmid=vmid, state="approved", resource_id=str(vm.id), node_resource_id=str(host.id))


def _topology_link(session, identity, scope, cluster_id, now, source, target, kind):
    relation = ResourceRelation
    pair = and_(relation.source_resource_id == source.id, relation.target_resource_id == target.id)
    if kind == "member_of":
        relevant = or_(relation.source_resource_id == source.id, relation.target_resource_id == source.id)
    else:
        pair = or_(pair, and_(relation.source_resource_id == target.id, relation.target_resource_id == source.id))
        networks = select(Resource.id).where(Resource.resource_type == "network")
        relevant = or_(
            and_(relation.source_resource_id == source.id, relation.target_resource_id.in_(networks)),
            and_(relation.target_resource_id == source.id, relation.source_resource_id.in_(networks)),
        )
    rows = session.execute(select(relation, pair.label("matches")).where(
        relation.relation_type == kind, relevant,
        or_(relation.valid_until.is_(None), relation.valid_until > now),
    ).order_by(relation.id).with_for_update()).all()
    for row, matches in rows:
        if not matches or row.valid_from > now:
            visible = session.execute(select(Resource.id, Resource.display_name).where(
                scope, Resource.id.in_((row.source_resource_id, row.target_resource_id)),
            ))
            endpoints = {id_: name for id_, name in visible}
            details = dict(subject=source.display_name, expected=target.display_name,
                           relation_type=kind, valid_from=row.valid_from.isoformat())
            if len(endpoints) == 2:
                details.update(current_source=endpoints[row.source_resource_id],
                               current_target=endpoints[row.target_resource_id])
            raise ImportConflict("relation_scheduled" if matches else f"{kind}_conflict", **details)
    if rows:
        return False

    method = "cluster/resources" if kind == "member_of" else "portal_confirmation"
    session.add(relation(
        id=uuid4(), source_resource_id=source.id, target_resource_id=target.id,
        relation_type=kind, source_type=SOURCE if kind == "member_of" else "manual",
        source_instance=cluster_id, valid_from=now, created_at=now, updated_at=now,
        evidence={"method": method, "approved_by": str(identity.actor_id), "observed_at": now.isoformat()},
    ))
    return True


def _approve_topology(session, caller, identity, scope, cluster, topology):
    now = session.scalar(select(func.clock_timestamp()))
    key = cluster.cluster_id
    resource, changed = _bind(session, caller, identity, scope, key, CLUSTER_IDENTIFIER, key,
                              "Proxmox", "cluster", topology.get("cluster_resource_id"), now, require_active=True)
    for node in topology["nodes"]:
        configured = cluster.existing_nodes.get(node)
        explicit = topology["node_resource_ids"].get(node)
        if configured and explicit and configured != explicit:
            raise ImportConflict("identity_conflict", subject=node)
        host, bound = _bind(session, caller, identity, scope, key, NODE_IDENTIFIER, node,
                            node, "physical_host", explicit or configured, now, require_active=True)
        linked = _topology_link(session, identity, scope, key, now, host, resource, "member_of")
        changed = changed or bound or linked
    if network_id := topology.get("network_resource_id"):
        network = session.scalar(select(Resource).where(
            Resource.id == network_id, Resource.resource_type == "network", scope,
            Resource.administrative_state == "active", Resource.archived_at.is_(None),
        ).with_for_update())
        if network is None:
            raise ImportConflict("network_not_editable")
        linked = _topology_link(session, identity, scope, key, now, resource, network, "connected_to")
        changed = changed or linked
    if changed:
        record_audit_event(session, actor_type=identity.actor_type, actor_id=identity.actor_id,
            action="inventory.proxmox.topology_approved", entity_type="inventory.resource", entity_id=resource.id,
            outcome="success", changes={"cluster": key, "nodes": topology["nodes"],
                                       "network_id": str(network_id) if network_id else None})
    return dict(state="approved", resource_id=str(resource.id))


def approve(session, caller, identity, scope, cluster, selection, topology=None):
    # Revalidate upstream while holding the import lock, so concurrent approvals
    # cannot apply an older view of a VM's node after a newer view.
    session.execute(text("SELECT pg_catalog.pg_advisory_xact_lock(:key)"), {"key": APPROVAL_LOCK})
    visible = cluster.candidates() if selection else {}
    outcome = None
    if topology is not None:
        nodes = cluster.nodes()
        if (topology["cluster_id"] != cluster.cluster_id or topology["nodes"] != nodes
                or any(visible.get(vm.vmid) != vm or vm.node not in nodes for vm in selection)):
            return [], dict(state="review", reason="topology_changed")
        try:
            with session.begin_nested():
                outcome = _approve_topology(session, caller, identity, scope, cluster, topology)
        except ImportConflict as error:
            return [], dict(state="review", reason=error.code, **error.details)
    results = []
    for requested in selection:
        candidate = visible.get(requested.vmid)
        if candidate != requested:
            results.append(dict(vmid=requested.vmid, state="review", reason="candidate_changed"))
            continue
        try:
            with session.begin_nested():
                result = _approve(session, caller, identity, scope, cluster, candidate)
        except ImportConflict as error:
            result = dict(vmid=requested.vmid, state="review", reason=error.code)
        results.append(result)
    return results, outcome
