"""PostgreSQL coordination metadata; importing this module performs no I/O."""
from sqlalchemy import (Table, Column, String, Integer, BigInteger, Boolean, DateTime,
    ForeignKey, ForeignKeyConstraint, CheckConstraint, UniqueConstraint, Index, text)
from sqlalchemy.dialects.postgresql import UUID, INET, JSONB
from app.core.models import Base

ACTIVE = "status IN ('reserved','in_flight','uncertain')"
def uid(name, *args, **kw): return Column(name, UUID(as_uuid=True), *args, **kw)
def stamp(name, **kw): return Column(name, DateTime(timezone=True), **kw)

class Instance(Base):
    __table__ = Table('instances', Base.metadata,
        uid('id', primary_key=True), Column('domain', String(16), nullable=False),
        uid('host_id', nullable=False), uid('boot_id', nullable=False),
        Column('os_pid', Integer, nullable=False), Column('start_ticks', BigInteger, nullable=False),
        Column('backend_pid', Integer, nullable=False), stamp('backend_start', nullable=False),
        Column('epoch', BigInteger, nullable=False, unique=True),
        Column('status', String(16), nullable=False), stamp('created_at', nullable=False),
        CheckConstraint("domain IN ('discovery','monitoring')", name='ck_instance_domain'),
        CheckConstraint("status IN ('ready','blocked','closed')", name='ck_instance_status'),
        CheckConstraint('os_pid>0 AND start_ticks>0 AND epoch>0', name='ck_instance_identity'),
        UniqueConstraint('id','epoch','domain',name='uq_instance_binding'), schema='network_control')

class Control(Base):
    __table__ = Table('control', Base.metadata,
        Column('id', Integer, primary_key=True), Column('paused',Boolean,nullable=False,server_default=text('true')),
        Column('runtime_role',String(63),nullable=False), Column('worker_role',String(63),nullable=False),
        Column('admin_role',String(63),nullable=False), Column('policy',JSONB,nullable=False,server_default=text("'{}'::jsonb")),
        CheckConstraint('id=1',name='ck_control_singleton'),
        CheckConstraint("jsonb_typeof(policy)='object'",name='ck_control_policy'),schema='network_control')

class IdentifierBarrier(Base):
    __table__ = Table('identifier_barriers',Base.metadata,
        uid('identifier_id',ForeignKey('inventory.resource_identifiers.id'),primary_key=True),
        Column('generation',BigInteger,nullable=False,server_default=text('1')),
        Column('status',String(12),nullable=False),uid('intent_id',unique=True),uid('actor_id'),
        stamp('closing_at'),stamp('closed_at'),uid('event_id'),
        CheckConstraint("status IN ('open','closing','closed')",name='ck_barrier_status'),
        CheckConstraint('generation>0',name='ck_barrier_generation'),
        CheckConstraint("(status='open' AND closing_at IS NULL AND closed_at IS NULL) OR (status='closing' AND intent_id IS NOT NULL AND closing_at IS NOT NULL AND closed_at IS NULL) OR (status='closed' AND closed_at IS NOT NULL)",name='ck_barrier_times'),schema='network_control')

class Operation(Base):
    __table__ = Table('operations',Base.metadata,
        uid('id',primary_key=True), Column('domain',String(16),nullable=False),
        uid('instance_id',nullable=False),Column('epoch',BigInteger,nullable=False),
        uid('run_id',ForeignKey('monitoring.runs.id',use_alter=True,name='fk_operation_run'),unique=True),
        uid('job_id',ForeignKey('discovery.jobs.id')),uid('identifier_id',ForeignKey('inventory.resource_identifiers.id')),
        Column('namespace',String(255),nullable=False),Column('target_ipv4',INET,nullable=False),
        Column('port',Integer,nullable=False),Column('slot_no',Integer,nullable=False),
        Column('status',String(16),nullable=False),stamp('created_at',nullable=False),stamp('started_at'),stamp('closed_at'),
        Column('closure_proof',String(32)),
        ForeignKeyConstraint(['instance_id','epoch','domain'],['network_control.instances.id','network_control.instances.epoch','network_control.instances.domain'],name='fk_operation_instance'),
        UniqueConstraint('id','run_id',name='uq_operation_run_binding'),
        CheckConstraint("(domain='monitoring' AND run_id IS NOT NULL AND job_id IS NULL AND identifier_id IS NOT NULL) OR (domain='discovery' AND job_id IS NOT NULL AND run_id IS NULL AND identifier_id IS NULL)",name='ck_operation_domain'),
        CheckConstraint("namespace COLLATE \"C\" ~ '^[a-z0-9][a-z0-9._:-]{0,254}$'",name='ck_operation_namespace'),
        CheckConstraint('family(target_ipv4)=4 AND masklen(target_ipv4)=32 AND port BETWEEN 1 AND 65535 AND slot_no BETWEEN 1 AND 10',name='ck_operation_endpoint'),
        CheckConstraint("status IN ('reserved','in_flight','uncertain','closed','interrupted')",name='ck_operation_status'),
        CheckConstraint("(status IN ('reserved','in_flight','uncertain') AND closed_at IS NULL AND closure_proof IS NULL) OR (status IN ('closed','interrupted') AND closed_at IS NOT NULL AND closure_proof IN ('no_socket_created','socket_closed','owner_dead'))",name='ck_operation_closure'),
        CheckConstraint("status<>'reserved' OR started_at IS NULL",name='ck_operation_start'),
        Index('uq_operation_active_slot','slot_no',unique=True,postgresql_where=text(ACTIVE)),
        Index('uq_operation_active_endpoint','namespace','target_ipv4','port',unique=True,postgresql_where=text(ACTIVE)),
        Index('ix_operation_identifier','identifier_id','status'),schema='network_control')

class RecoveryReceipt(Base):
    __table__=Table('recovery_receipts',Base.metadata,
        uid('id',primary_key=True),uid('instance_id',ForeignKey('network_control.instances.id'),nullable=False),
        Column('proof',JSONB,nullable=False),stamp('created_at',nullable=False),
        CheckConstraint("jsonb_typeof(proof)='object'",name='ck_recovery_proof'),schema='network_control')
