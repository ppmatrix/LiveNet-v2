"""Transactional approval of guests and topology from the configured Proxmox cluster."""

from dataclasses import dataclass
from uuid import UUID, uuid4

from sqlalchemy import and_, func, or_, select, text

from app.audit.service import record_audit_event
from app.inventory import service
from app.inventory.network_links import RELATION_WRITE_LOCK
from app.inventory.models import Resource, ResourceIdentifier, ResourceRelation
from app.inventory.proxmox import Candidate, CLUSTER_IDENTIFIER, GUEST_TYPES, LXC_IDENTIFIER, NODE_IDENTIFIER, SOURCE, VM_IDENTIFIER



GUEST_IDENTIFIERS = (VM_IDENTIFIER, LXC_IDENTIFIER)


@dataclass(frozen=True)
class GuestApproval:
    candidate: Candidate
    mode: str
    resource_id: UUID | None = None
    replace_host_ids: frozenset[UUID] = frozenset()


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


def review_inventory(session, scope, cluster, candidates):
    """Return visible bindings and reliable evidence of previously known IDs missing upstream."""
    now = session.scalar(select(func.statement_timestamp()))
    identifier = ResourceIdentifier
    rows = session.execute(select(identifier.identifier_type, identifier.normalized_value, Resource.id)
                           .join(Resource, Resource.id == identifier.resource_id).where(
        scope, identifier.identifier_type.in_(GUEST_IDENTIFIERS), identifier.source_type == SOURCE,
        identifier.namespace == cluster.cluster_id, active(identifier, now),
    ))
    kind_for = {identifier_type: kind for kind, (identifier_type, _) in GUEST_TYPES.items()}
    matches = {}
    for kind, key, rid in rows:
        matches.setdefault((kind_for[kind], key), []).append(rid)
    known = set(matches)
    configured = set(session.scalars(select(Resource.id).where(
        scope, Resource.id.in_(cluster.existing_vms.values()), Resource.resource_type == "virtual_machine",
        Resource.archived_at.is_(None), Resource.administrative_state != "archived",
    ))) if cluster.existing_vms else set()
    known.update(("qemu", str(vmid)) for vmid, rid in cluster.existing_vms.items() if rid in configured)
    missing = known - {(candidate.kind, str(candidate.vmid)) for candidate in candidates.values()}
    items = []
    for candidate in candidates.values():
        item = candidate.public()
        bindings = matches.get((candidate.kind, str(candidate.vmid)), [])
        if len(bindings) == 1:
            item["binding"] = {"mode": "registered", "resource_id": str(bindings[0])}
        elif not bindings and candidate.kind == "qemu" and cluster.existing_vms.get(candidate.vmid) in configured:
            item["binding"] = {"mode": "configured", "resource_id": str(cluster.existing_vms[candidate.vmid])}
        items.append(item)
    return items, len(missing)


def _bind(session, caller, identity, scope, cluster, kind, key, name, resource_type, explicit, now, *, require_active=False, allow_name_collision=False):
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
        if collision and not allow_name_collision:
            raise ImportConflict("association_required", subject=name)
        data = dict(resource_type=resource_type, display_name=name, description=None, attributes={})
        if caller.can_create(identity, data) is not True:
            raise ImportConflict("resource_not_editable", subject=name)
        resource = service.create_resource(session, data, identity)

    previous = session.scalars(select(ResourceIdentifier.id).where(
        ResourceIdentifier.resource_id == resource.id,
        ResourceIdentifier.identifier_type.in_((*GUEST_IDENTIFIERS, NODE_IDENTIFIER, CLUSTER_IDENTIFIER)),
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


def _approve(session, caller, identity, scope, cluster, candidate, approval):
    now = session.scalar(select(func.clock_timestamp()))
    vmid, node = candidate.vmid, candidate.node
    cluster_id = cluster.cluster_id
    kind, resource_type = GUEST_TYPES[candidate.kind]
    other_kind = LXC_IDENTIFIER if kind == VM_IDENTIFIER else VM_IDENTIFIER
    if _identifier(session, kind=other_kind, key=str(vmid), cluster=cluster_id, now=now):
        raise ImportConflict("identity_conflict")
    configured = cluster.existing_vms.get(vmid)
    if configured and candidate.kind != "qemu":
        raise ImportConflict("identity_conflict")
    matches = _identifier(session, kind=kind, key=str(vmid), cluster=cluster_id, now=now)
    if approval.mode == "reuse" and (len(matches) != 1 or matches[0].resource_id != approval.resource_id):
        raise ImportConflict("identity_conflict")
    if approval.mode == "create" and matches:
        raise ImportConflict("identity_conflict")
    if configured and approval.resource_id and configured != approval.resource_id:
        raise ImportConflict("identity_conflict")
    if configured and approval.mode == "create":
        raise ImportConflict("association_required")
    vm, vm_new = _bind(session, caller, identity, scope, cluster_id, kind, str(vmid), candidate.name,
                       resource_type, approval.resource_id or configured, now,
                       allow_name_collision=approval.mode == "create")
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
    closed = []
    reviewed = approval.replace_host_ids
    visible_reviewed = set(session.scalars(select(Resource.id).where(
        scope, Resource.id.in_(reviewed),
    ))) if reviewed else set()
    for row in relations:
        if row.source_resource_id == host.id and row.valid_from <= now:
            matching = True
            continue
        managed = row.source_type == SOURCE and row.source_instance == cluster_id
        confirmed = row.source_type == "manual" and row.source_resource_id in visible_reviewed
        if row.valid_from >= now or not (managed or confirmed):
            raise ImportConflict("hosting_conflict")
        row.valid_until = row.updated_at = now
        closed.append(str(row.id))
    if not matching:
        session.add(relation(
            id=uuid4(), source_resource_id=host.id, target_resource_id=vm.id,
            relation_type="hosts", source_type=SOURCE, source_instance=cluster_id,
            evidence={"method": "cluster/resources", "node": node, "vmid": vmid, "kind": candidate.kind,
                      "approved_by": str(identity.actor_id), "observed_at": now.isoformat()},
            valid_from=now, created_at=now, updated_at=now,
        ))
    if vm_new or host_new or closed or not matching:
        record_audit_event(session, actor_type=identity.actor_type, actor_id=identity.actor_id,
            action="inventory.proxmox.approved", entity_type="inventory.resource", entity_id=vm.id,
            outcome="success", changes={"cluster": cluster_id, "vmid": vmid, "node": node, "kind": candidate.kind,
                "closed_host_relations": closed})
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
    session.execute(text("SELECT pg_catalog.pg_advisory_xact_lock(:key)"), {"key": RELATION_WRITE_LOCK})
    visible = cluster.candidates() if selection else {}
    outcome = None
    if topology is not None:
        nodes = cluster.nodes()
        if (topology["cluster_id"] != cluster.cluster_id or topology["nodes"] != nodes
                or any(visible.get(a.candidate.vmid) != a.candidate or a.candidate.node not in nodes for a in selection)):
            return [], dict(state="review", reason="topology_changed")
        try:
            with session.begin_nested():
                outcome = _approve_topology(session, caller, identity, scope, cluster, topology)
        except ImportConflict as error:
            return [], dict(state="review", reason=error.code, **error.details)
    results = []
    for approval in selection:
        requested = approval.candidate
        candidate = visible.get(requested.vmid)
        if candidate != requested:
            results.append(dict(vmid=requested.vmid, state="review", reason="candidate_changed"))
            continue
        try:
            with session.begin_nested():
                result = _approve(session, caller, identity, scope, cluster, candidate, approval)
        except ImportConflict as error:
            result = dict(vmid=requested.vmid, state="review", reason=error.code)
        results.append(result)
    return results, outcome
