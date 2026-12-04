"""Network connections are reciprocal and retain their validity history."""
from uuid import uuid4

from sqlalchemy import and_, func, or_, select, text

from app.audit.service import record_audit_event
from app.inventory.models import Resource, ResourceRelation
from app.inventory.service import _active_relation

# Shared with Proxmox topology approval.
RELATION_WRITE_LOCK = 701030118


class NetworkLinkError(Exception):
    def __init__(self, status, code, message):
        self.status, self.code, self.message = status, code, message


def _links(resource_id, scope, network_ids=()):
    relation = ResourceRelation
    query = select(Resource, relation).join(relation, or_(
        and_(relation.source_resource_id == resource_id, relation.target_resource_id == Resource.id),
        and_(relation.target_resource_id == resource_id, relation.source_resource_id == Resource.id),
    )).where(scope, Resource.resource_type == 'network', relation.relation_type == 'connected_to')
    if network_ids:
        query = query.where(Resource.id.in_(network_ids))
    return query.order_by(Resource.display_name, Resource.id, relation.id)


def current_links(session, scope, resource_id):
    rows = session.execute(_links(resource_id, scope).where(*_active_relation(func.statement_timestamp())))
    networks = {}
    for network, relation in rows:
        item = networks.setdefault(network.id, dict(id=str(network.id), display_name=network.display_name, editable=True))
        item['editable'] = item['editable'] and relation.source_type == 'manual'
    return list(networks.values())


def set_link(session, identity, read_scope, write_scope, resource_id, network_id, previous_id=None):
    if resource_id == network_id or resource_id == previous_id:
        raise NetworkLinkError(400,'invalid_network_link','Selecione uma rede distinta do recurso.')
    session.execute(text('SELECT pg_catalog.pg_advisory_xact_lock(:key)'), {'key': RELATION_WRITE_LOCK})
    ids = {resource_id, network_id}
    if previous_id is not None:
        ids.add(previous_id)
    endpoints = {resource.id:resource for resource in session.scalars(
        select(Resource).where(Resource.id.in_(ids),read_scope).order_by(Resource.id).with_for_update()
    )}
    subject = session.scalar(select(Resource).where(Resource.id==resource_id,write_scope))
    if len(endpoints)!=len(ids) or subject is None:
        raise NetworkLinkError(404,'not_found','Recurso ou rede não encontrado.')
    network = endpoints[network_id]
    if (subject.resource_type=='network' or network.resource_type!='network'
            or (previous_id is not None and endpoints[previous_id].resource_type!='network')):
        raise NetworkLinkError(400,'invalid_network_link','A ligação exige um recurso e uma rede.')
    if any(resource.administrative_state!='active' or resource.archived_at is not None for resource in (subject,network)):
        raise NetworkLinkError(409,'inactive_network_link','O recurso e a nova rede têm de estar ativos.')

    now = session.scalar(select(func.clock_timestamp()))
    relation = ResourceRelation
    rows = session.execute(_links(resource_id,read_scope,ids-{resource_id}).where(
        or_(relation.valid_until.is_(None),relation.valid_until>now)
    ).with_for_update(of=relation)).all()
    active = [row for linked,row in rows if linked.id==network_id and row.valid_from<=now]
    if not active and any(linked.id==network_id for linked,_ in rows):
        raise NetworkLinkError(409,'network_link_scheduled','Já existe uma ligação futura a esta rede.')
    previous = [row for linked,row in rows if previous_id!=network_id and linked.id==previous_id and row.valid_from<=now]
    if previous_id is not None and previous_id!=network_id and not previous and not active:
        raise NetworkLinkError(409,'network_link_changed','A ligação a alterar já não está vigente. Consulte a ficha.')
    if any(row.source_type!='manual' for row in previous):
        raise NetworkLinkError(409,'network_link_read_only','Esta ligação tem origem noutra integração.')

    for row in previous:
        row.valid_until = row.updated_at = now
    if not active:
        session.add(relation(id=uuid4(),source_resource_id=resource_id,target_resource_id=network_id,
                             relation_type='connected_to',source_type='manual',valid_from=now,
                             created_at=now,updated_at=now,
                             evidence={'method':'portal_confirmation','approved_by':str(identity.actor_id)}))
    if previous or not active:
        record_audit_event(session,actor_type=identity.actor_type,actor_id=identity.actor_id,
            action='inventory.network_link.updated',entity_type='inventory.resource',entity_id=resource_id,
            outcome='success',changes={'network_id':str(network_id),'closed_relation_ids':[str(row.id) for row in previous]})
        session.flush()
    return current_links(session,read_scope,resource_id)
