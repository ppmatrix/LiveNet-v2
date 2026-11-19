"""MON-DISP-01 PostgreSQL models, with no scheduler/executor or startup hooks."""
from sqlalchemy import (Table,Column,String,Integer,BigInteger,Boolean,DateTime,ForeignKey,
    ForeignKeyConstraint,UniqueConstraint,CheckConstraint,Index,text)
from sqlalchemy.dialects.postgresql import UUID,INET,JSONB
from app.core.models import Base
from app.network_control.models import uid,stamp

class Check(Base):
    __table__=Table('checks',Base.metadata,
        uid('id',primary_key=True),uid('resource_id',ForeignKey('inventory.resources.id'),nullable=False),
        Column('current_revision',BigInteger,nullable=False),Column('row_version',BigInteger,nullable=False),
        Column('enabled',Boolean,nullable=False,server_default=text('false')),
        Column('authorization_generation',BigInteger,nullable=False),
        uid('created_by',ForeignKey('security.local_users.id'),nullable=False),stamp('created_at',nullable=False),stamp('updated_at',nullable=False),
        Column('blocked_reason',String(40)),
        UniqueConstraint('id','resource_id',name='uq_check_resource'),
        ForeignKeyConstraint(['id','current_revision'],['monitoring.check_versions.check_id','monitoring.check_versions.revision'],
            name='fk_check_current_revision',use_alter=True,deferrable=True,initially='DEFERRED'),
        CheckConstraint('current_revision>0 AND row_version>0 AND authorization_generation>0',name='ck_check_versions'),
        Index('ix_check_resource','resource_id','id'),schema='monitoring')

class CheckVersion(Base):
    __table__=Table('check_versions',Base.metadata,
        uid('check_id',primary_key=True),Column('revision',BigInteger,primary_key=True),
        uid('resource_id',nullable=False),uid('identifier_id',nullable=False),Column('namespace',String(255),nullable=False),
        Column('target_ipv4',INET,nullable=False),Column('port',Integer,nullable=False),
        Column('interval_seconds',Integer,nullable=False,server_default=text('60')),
        Column('timeout_ms',Integer,nullable=False,server_default=text('3000')),
        uid('created_by',ForeignKey('security.local_users.id'),nullable=False),stamp('created_at',nullable=False),
        ForeignKeyConstraint(['check_id','resource_id'],['monitoring.checks.id','monitoring.checks.resource_id'],name='fk_version_check'),
        ForeignKeyConstraint(['identifier_id','resource_id'],['inventory.resource_identifiers.id','inventory.resource_identifiers.resource_id'],name='fk_version_identifier'),
        CheckConstraint('revision>0 AND port BETWEEN 1 AND 65535 AND interval_seconds>=30 AND timeout_ms BETWEEN 1 AND 10000',name='ck_version_values'),
        CheckConstraint('family(target_ipv4)=4 AND masklen(target_ipv4)=32',name='ck_version_ipv4'),
        CheckConstraint("namespace COLLATE \"C\" ~ '^[a-z0-9][a-z0-9._:-]{0,254}$'",name='ck_version_namespace'),schema='monitoring')

class Schedule(Base):
    __table__=Table('schedule',Base.metadata,
        uid('check_id',ForeignKey('monitoring.checks.id'),primary_key=True),Column('generation',BigInteger,nullable=False),
        stamp('anchor_at'),stamp('next_due_at'),Column('next_sequence',BigInteger,nullable=False),stamp('last_slot'),
        CheckConstraint('generation>0 AND next_sequence>0',name='ck_schedule_sequence'),
        Index('ix_schedule_due','next_due_at','check_id'),schema='monitoring')

class Run(Base):
    __table__=Table('runs',Base.metadata,
        uid('id',primary_key=True),uid('check_id',nullable=False),Column('revision',BigInteger,nullable=False),
        Column('generation',BigInteger,nullable=False),Column('sequence',BigInteger,nullable=False),
        stamp('scheduled_for',nullable=False),uid('instance_id',ForeignKey('network_control.instances.id'),nullable=False),
        Column('epoch',BigInteger,nullable=False),Column('status',String(24),nullable=False),
        stamp('created_at',nullable=False),stamp('started_at'),stamp('finished_at'),
        ForeignKeyConstraint(['check_id','revision'],['monitoring.check_versions.check_id','monitoring.check_versions.revision'],name='fk_run_version'),
        UniqueConstraint('check_id','sequence',name='uq_run_sequence'),
        UniqueConstraint('check_id','generation','scheduled_for',name='uq_run_occurrence'),
        UniqueConstraint('id','check_id','revision','sequence',name='uq_run_context'),
        CheckConstraint('generation>0 AND sequence>0 AND epoch>0',name='ck_run_sequence'),
        CheckConstraint("status IN ('admitted','running','uncertain','completed','interrupted','skipped_capacity','skipped_overlap')",name='ck_run_status'),
        CheckConstraint("(status IN ('admitted','running','uncertain') AND finished_at IS NULL) OR (status IN ('completed','interrupted','skipped_capacity','skipped_overlap') AND finished_at IS NOT NULL)",name='ck_run_terminal'),
        Index('uq_run_active_check','check_id',unique=True,postgresql_where=text("status IN ('admitted','running','uncertain')")),schema='monitoring')

class Result(Base):
    __table__=Table('results',Base.metadata,
        uid('id',primary_key=True),uid('run_id',unique=True,nullable=False),uid('operation_id',nullable=False,unique=True),
        uid('check_id',nullable=False),Column('revision',BigInteger,nullable=False),Column('sequence',BigInteger,nullable=False),
        Column('technical_code',String(32),nullable=False),Column('eligible',Boolean,nullable=False),Column('success',Boolean,nullable=False),
        stamp('completed_at',nullable=False),Column('duration_ms',Integer,nullable=False),
        Column('application_reason',String(40),nullable=False),
        ForeignKeyConstraint(['run_id','check_id','revision','sequence'],['monitoring.runs.id','monitoring.runs.check_id','monitoring.runs.revision','monitoring.runs.sequence'],name='fk_result_context'),
        ForeignKeyConstraint(['operation_id','run_id'],['network_control.operations.id','network_control.operations.run_id'],name='fk_result_operation'),
        UniqueConstraint('id','check_id','revision',name='uq_result_context'),
        CheckConstraint('duration_ms>=0',name='ck_result_duration'),
        CheckConstraint("technical_code IN ('connected','refused','timeout','network_error','local_error','unclassified_error')",name='ck_result_code'),
        CheckConstraint("success=(technical_code='connected') AND eligible=(technical_code IN ('connected','refused','timeout','network_error'))",name='ck_result_classification'),
        Index('ix_result_history','check_id','completed_at','id'),schema='monitoring')

class State(Base):
    __table__=Table('states',Base.metadata,
        uid('check_id',primary_key=True),Column('revision',BigInteger,primary_key=True),Column('generation',BigInteger,nullable=False),
        Column('confirmed_state',String(12),nullable=False),Column('failure_count',Integer,nullable=False),Column('success_count',Integer,nullable=False),
        Column('last_processed_sequence',BigInteger,nullable=False),uid('last_result_id'),
        stamp('last_eligible_completed_at'),stamp('updated_at',nullable=False),
        ForeignKeyConstraint(['check_id','revision'],['monitoring.check_versions.check_id','monitoring.check_versions.revision'],name='fk_state_version'),
        ForeignKeyConstraint(['last_result_id','check_id','revision'],['monitoring.results.id','monitoring.results.check_id','monitoring.results.revision'],name='fk_state_result',use_alter=True),
        CheckConstraint("confirmed_state IN ('unknown','up','down')",name='ck_state_value'),
        CheckConstraint('generation>0 AND failure_count BETWEEN 0 AND 3 AND success_count BETWEEN 0 AND 2 AND last_processed_sequence>=0 AND (failure_count=0 OR success_count=0)',name='ck_state_counters'),schema='monitoring')

class Transition(Base):
    __table__=Table('transitions',Base.metadata,
        uid('id',primary_key=True),uid('check_id',nullable=False),Column('revision',BigInteger,nullable=False),
        uid('result_id',unique=True,nullable=False),Column('before_state',String(12),nullable=False),Column('after_state',String(12),nullable=False),
        stamp('occurred_at',nullable=False),Column('reason',String(32),nullable=False),
        ForeignKeyConstraint(['result_id','check_id','revision'],['monitoring.results.id','monitoring.results.check_id','monitoring.results.revision'],name='fk_transition_result'),
        CheckConstraint("before_state IN ('unknown','up','down') AND after_state IN ('up','down') AND before_state<>after_state",name='ck_transition_change'),
        Index('ix_transition_history','check_id','occurred_at','id'),schema='monitoring')

class CommandReceipt(Base):
    __table__=Table('command_receipts',Base.metadata,
        uid('actor_id',ForeignKey('security.local_users.id'),primary_key=True),uid('request_id',primary_key=True),
        uid('check_id',ForeignKey('monitoring.checks.id'),nullable=False),Column('request_hash',String(64),nullable=False),
        Column('action',String(24),nullable=False),Column('response',JSONB,nullable=False),
        uid('event_id',ForeignKey('audit.events.id'),nullable=False),stamp('created_at',nullable=False),
        CheckConstraint("request_hash ~ '^[0-9a-f]{64}$' AND jsonb_typeof(response)='object'",name='ck_receipt_content'),schema='monitoring')
