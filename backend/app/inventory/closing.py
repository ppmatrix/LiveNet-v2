"""C1/C2 HTTP adapter. No probes, ownership adoption or automatic recovery."""
from threading import Event
from time import monotonic
from uuid import UUID, uuid4

from sqlalchemy import select, text
from sqlalchemy.exc import DBAPIError

from . import identifiers as legacy
from .models import ResourceIdentifier
from .service import ResourceConflict, ArchivedResource
from app.network_control.controller import Blocked


class IdentifierCloser:
    def __init__(self, controllers=lambda:(), *, timeout=2.0, clock=monotonic, wait=None):
        if not 0<timeout<=3:raise ValueError('INVALID_CLOSE_BUDGET')
        self.controllers,self.timeout,self.clock=controllers,timeout,clock
        self.wait=wait or Event().wait

    @staticmethod
    def _budget(session,readonly=False):
        if readonly:session.execute(text('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY'))
        session.execute(text("SET LOCAL statement_timeout='500ms'"))
        session.execute(text("SET LOCAL lock_timeout='100ms'"))

    @staticmethod
    def _row(session,rid,iid,scope,expected):
        parent=legacy.resource(session,rid,scope)
        row=session.scalar(select(ResourceIdentifier).where(ResourceIdentifier.id==iid,ResourceIdentifier.resource_id==rid))
        if row is None:raise legacy.IdentifierError(404,'not_found')
        legacy.editable(parent)
        if row.source_type!='manual' or row.identifier_type not in ('ipv4','IPv4'):
            raise legacy.IdentifierError(409,'identifier_read_only')
        legacy.version(parent,expected,noop=row.valid_until is not None)
        return parent,row

    def _snapshot(self,deps,rid,iid,identity,scope,expected):
        with deps.open_session() as session:
            with session.begin():
                self._budget(session,True)
                parent,row=self._row(session,rid,iid,scope,expected)
                state=session.scalar(text('SELECT network_control.inspect_identifier(:id,:actor)'),dict(id=iid,actor=identity.actor_id))
                return state,legacy.result(row,parent,False)

    @staticmethod
    def describe(session,payload):
        # Caller has already selected ONLY authorized resource identifiers.
        rows=payload['items'] if 'items' in payload else [payload['identifier']]
        for row in rows:
            row['network_admission']=session.scalar(text('SELECT network_control.identifier_state(:id)'),dict(id=UUID(row['id'])))
        return payload

    def close(self,deps,rid,iid,data,identity,scope):
        expected=data['row_version']
        try:
            # No resource FOR UPDATE before the SQL barrier/address locks.
            with deps.open_session() as session:
                with session.begin():
                    self._budget(session)
                    self._row(session,rid,iid,scope,expected)
                    result=session.scalar(text('SELECT network_control.begin_identifier_close(:id,:actor,:version,:intent)'),
                        dict(id=iid,actor=identity.actor_id,version=expected,intent=uuid4()))
                    session.expire_all();self._row(session,rid,iid,scope,expected)
            state,payload=self._snapshot(deps,rid,iid,identity,scope,expected)
            if state['barrier'] and state['barrier']['status']=='closed' and not state['pending'] and payload['identifier']['valid_until'] is not None:
                return payload  # A concurrent authorized request already completed C2.
            if result['state']=='closed':
                if not state['barrier'] or state['barrier']['status']!='closed' or state['pending']:
                    raise Blocked('CLOSE_CONFIRMATION_UNCERTAIN')
                return payload
            if not state['barrier'] or state['barrier']['status']!='closing':
                raise Blocked('C1_CONFIRMATION_UNCERTAIN')
            intent=UUID(state['barrier']['intent_id'])
            deadline=self.clock()+self.timeout
            while True:
                if self.clock()>=deadline:raise Blocked('CLOSE_DRAIN_TIMEOUT')
                if not state['pending']:break
                owners={c.instance:c for c in self.controllers()}
                for operation in state['pending']:
                    owner=owners.get(UUID(operation['instance_id']))
                    if owner is not None:
                        try:owner.settle(UUID(operation['operation_id']),wait_seconds=0)
                        except Blocked:pass  # Request cancellation, never claim physical quiescence.
                self.wait(min(.05,max(0,deadline-self.clock())))
                state,_=self._snapshot(deps,rid,iid,identity,scope,expected)
            # The database rechecks zero unresolved reservations under C2 locks.
            with deps.open_session() as session:
                with session.begin():
                    self._budget(session)
                    self._row(session,rid,iid,scope,expected)
                    closed=session.scalar(text('SELECT network_control.finish_identifier_close(:id,:actor,:version,:intent)'),
                        dict(id=iid,actor=identity.actor_id,version=expected,intent=intent))
                    session.expire_all();self._row(session,rid,iid,scope,expected)
            state,payload=self._snapshot(deps,rid,iid,identity,scope,expected)
            if not state['barrier'] or state['barrier']['status']!='closed' or state['pending'] or payload['identifier']['valid_until'] is None:
                raise Blocked('C2_CONFIRMATION_UNCERTAIN')
            payload['changed']=closed['changed']
            return payload
        except DBAPIError as error:
            message=getattr(getattr(error.orig,'diag',None),'message_primary','')
            if message=='MON_VERSION_CONFLICT':raise ResourceConflict() from None
            if message=='MON_RESOURCE_ARCHIVED':raise ArchivedResource() from None
            if message=='MON_TEMPORAL_CONFLICT':raise legacy.IdentifierError(409,'temporal_conflict') from None
            if message=='MON_IDENTIFIER_READ_ONLY':raise legacy.IdentifierError(409,'identifier_read_only') from None
            if getattr(error.orig,'sqlstate',None)=='42501':raise legacy.IdentifierError(403,'forbidden') from None
            raise legacy.IdentifierError(503,'operation_busy') from None
        except (legacy.IdentifierError,ResourceConflict,ArchivedResource):raise
        except Exception:
            # Includes COMMIT uncertainty. C1 remains durable; no retry/unblock.
            raise legacy.IdentifierError(503,'operation_busy') from None
