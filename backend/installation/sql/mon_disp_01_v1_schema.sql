-- Frozen MON-DISP-01 v1 schema. Future changes require a new migration.


CREATE TABLE network_control.control (
	id SERIAL NOT NULL,
	paused BOOLEAN DEFAULT true NOT NULL,
	runtime_role VARCHAR(63) NOT NULL,
	worker_role VARCHAR(63) NOT NULL,
	admin_role VARCHAR(63) NOT NULL,
	policy JSONB DEFAULT '{}'::jsonb NOT NULL,
	PRIMARY KEY (id),
	CONSTRAINT ck_control_singleton CHECK (id=1),
	CONSTRAINT ck_control_policy CHECK (jsonb_typeof(policy)='object')
)

;


CREATE TABLE network_control.instances (
	id UUID NOT NULL,
	domain VARCHAR(16) NOT NULL,
	host_id UUID NOT NULL,
	boot_id UUID NOT NULL,
	os_pid INTEGER NOT NULL,
	start_ticks BIGINT NOT NULL,
	backend_pid INTEGER NOT NULL,
	backend_start TIMESTAMP WITH TIME ZONE NOT NULL,
	epoch BIGINT NOT NULL,
	status VARCHAR(16) NOT NULL,
	created_at TIMESTAMP WITH TIME ZONE NOT NULL,
	PRIMARY KEY (id),
	CONSTRAINT ck_instance_domain CHECK (domain IN ('discovery','monitoring')),
	CONSTRAINT ck_instance_status CHECK (status IN ('ready','blocked','closed')),
	CONSTRAINT ck_instance_identity CHECK (os_pid>0 AND start_ticks>0 AND epoch>0),
	CONSTRAINT uq_instance_binding UNIQUE (id, epoch, domain),
	UNIQUE (epoch)
)

;


CREATE TABLE monitoring.checks (
	id UUID NOT NULL,
	resource_id UUID NOT NULL,
	current_revision BIGINT NOT NULL,
	row_version BIGINT NOT NULL,
	enabled BOOLEAN DEFAULT false NOT NULL,
	authorization_generation BIGINT NOT NULL,
	created_by UUID NOT NULL,
	created_at TIMESTAMP WITH TIME ZONE NOT NULL,
	updated_at TIMESTAMP WITH TIME ZONE NOT NULL,
	blocked_reason VARCHAR(40),
	PRIMARY KEY (id),
	CONSTRAINT uq_check_resource UNIQUE (id, resource_id),
	CONSTRAINT ck_check_versions CHECK (current_revision>0 AND row_version>0 AND authorization_generation>0),
	FOREIGN KEY(resource_id) REFERENCES inventory.resources (id),
	FOREIGN KEY(created_by) REFERENCES security.local_users (id)
)

;


CREATE TABLE network_control.recovery_receipts (
	id UUID NOT NULL,
	instance_id UUID NOT NULL,
	proof JSONB NOT NULL,
	created_at TIMESTAMP WITH TIME ZONE NOT NULL,
	PRIMARY KEY (id),
	CONSTRAINT ck_recovery_proof CHECK (jsonb_typeof(proof)='object'),
	FOREIGN KEY(instance_id) REFERENCES network_control.instances (id)
)

;


CREATE TABLE monitoring.check_versions (
	check_id UUID NOT NULL,
	revision BIGINT NOT NULL,
	resource_id UUID NOT NULL,
	identifier_id UUID NOT NULL,
	namespace VARCHAR(255) NOT NULL,
	target_ipv4 INET NOT NULL,
	port INTEGER NOT NULL,
	interval_seconds INTEGER DEFAULT 60 NOT NULL,
	timeout_ms INTEGER DEFAULT 3000 NOT NULL,
	created_by UUID NOT NULL,
	created_at TIMESTAMP WITH TIME ZONE NOT NULL,
	PRIMARY KEY (check_id, revision),
	CONSTRAINT fk_version_check FOREIGN KEY(check_id, resource_id) REFERENCES monitoring.checks (id, resource_id),
	CONSTRAINT fk_version_identifier FOREIGN KEY(identifier_id, resource_id) REFERENCES inventory.resource_identifiers (id, resource_id),
	CONSTRAINT ck_version_values CHECK (revision>0 AND port BETWEEN 1 AND 65535 AND interval_seconds>=30 AND timeout_ms BETWEEN 1 AND 10000),
	CONSTRAINT ck_version_ipv4 CHECK (family(target_ipv4)=4 AND masklen(target_ipv4)=32),
	CONSTRAINT ck_version_namespace CHECK (namespace COLLATE "C" ~ '^[a-z0-9][a-z0-9._:-]{0,254}$'),
	FOREIGN KEY(created_by) REFERENCES security.local_users (id)
)

;


CREATE TABLE monitoring.command_receipts (
	actor_id UUID NOT NULL,
	request_id UUID NOT NULL,
	check_id UUID NOT NULL,
	request_hash VARCHAR(64) NOT NULL,
	action VARCHAR(24) NOT NULL,
	response JSONB NOT NULL,
	event_id UUID NOT NULL,
	created_at TIMESTAMP WITH TIME ZONE NOT NULL,
	PRIMARY KEY (actor_id, request_id),
	CONSTRAINT ck_receipt_content CHECK (request_hash ~ '^[0-9a-f]{64}$' AND jsonb_typeof(response)='object'),
	FOREIGN KEY(actor_id) REFERENCES security.local_users (id),
	FOREIGN KEY(check_id) REFERENCES monitoring.checks (id),
	FOREIGN KEY(event_id) REFERENCES audit.events (id)
)

;


CREATE TABLE monitoring.schedule (
	check_id UUID NOT NULL,
	generation BIGINT NOT NULL,
	anchor_at TIMESTAMP WITH TIME ZONE,
	next_due_at TIMESTAMP WITH TIME ZONE,
	next_sequence BIGINT NOT NULL,
	last_slot TIMESTAMP WITH TIME ZONE,
	PRIMARY KEY (check_id),
	CONSTRAINT ck_schedule_sequence CHECK (generation>0 AND next_sequence>0),
	FOREIGN KEY(check_id) REFERENCES monitoring.checks (id)
)

;


CREATE TABLE network_control.identifier_barriers (
	identifier_id UUID NOT NULL,
	generation BIGINT DEFAULT 1 NOT NULL,
	status VARCHAR(12) NOT NULL,
	intent_id UUID,
	actor_id UUID,
	closing_at TIMESTAMP WITH TIME ZONE,
	closed_at TIMESTAMP WITH TIME ZONE,
	event_id UUID,
	PRIMARY KEY (identifier_id),
	CONSTRAINT ck_barrier_status CHECK (status IN ('open','closing','closed')),
	CONSTRAINT ck_barrier_generation CHECK (generation>0),
	CONSTRAINT ck_barrier_times CHECK ((status='open' AND closing_at IS NULL AND closed_at IS NULL) OR (status='closing' AND intent_id IS NOT NULL AND closing_at IS NOT NULL AND closed_at IS NULL) OR (status='closed' AND closed_at IS NOT NULL)),
	FOREIGN KEY(identifier_id) REFERENCES inventory.resource_identifiers (id),
	UNIQUE (intent_id)
)

;


CREATE TABLE network_control.operations (
	id UUID NOT NULL,
	domain VARCHAR(16) NOT NULL,
	instance_id UUID NOT NULL,
	epoch BIGINT NOT NULL,
	run_id UUID,
	job_id UUID,
	identifier_id UUID,
	namespace VARCHAR(255) NOT NULL,
	target_ipv4 INET NOT NULL,
	port INTEGER NOT NULL,
	slot_no INTEGER NOT NULL,
	status VARCHAR(16) NOT NULL,
	created_at TIMESTAMP WITH TIME ZONE NOT NULL,
	started_at TIMESTAMP WITH TIME ZONE,
	closed_at TIMESTAMP WITH TIME ZONE,
	closure_proof VARCHAR(32),
	PRIMARY KEY (id),
	CONSTRAINT fk_operation_instance FOREIGN KEY(instance_id, epoch, domain) REFERENCES network_control.instances (id, epoch, domain),
	CONSTRAINT uq_operation_run_binding UNIQUE (id, run_id),
	CONSTRAINT ck_operation_domain CHECK ((domain='monitoring' AND run_id IS NOT NULL AND job_id IS NULL AND identifier_id IS NOT NULL) OR (domain='discovery' AND job_id IS NOT NULL AND run_id IS NULL AND identifier_id IS NULL)),
	CONSTRAINT ck_operation_namespace CHECK (namespace COLLATE "C" ~ '^[a-z0-9][a-z0-9._:-]{0,254}$'),
	CONSTRAINT ck_operation_endpoint CHECK (family(target_ipv4)=4 AND masklen(target_ipv4)=32 AND port BETWEEN 1 AND 65535 AND slot_no BETWEEN 1 AND 10),
	CONSTRAINT ck_operation_status CHECK (status IN ('reserved','in_flight','uncertain','closed','interrupted')),
	CONSTRAINT ck_operation_closure CHECK ((status IN ('reserved','in_flight','uncertain') AND closed_at IS NULL AND closure_proof IS NULL) OR (status IN ('closed','interrupted') AND closed_at IS NOT NULL AND closure_proof IN ('no_socket_created','socket_closed','owner_dead'))),
	CONSTRAINT ck_operation_start CHECK (status<>'reserved' OR started_at IS NULL),
	UNIQUE (run_id),
	FOREIGN KEY(job_id) REFERENCES discovery.jobs (id),
	FOREIGN KEY(identifier_id) REFERENCES inventory.resource_identifiers (id)
)

;


CREATE TABLE monitoring.runs (
	id UUID NOT NULL,
	check_id UUID NOT NULL,
	revision BIGINT NOT NULL,
	generation BIGINT NOT NULL,
	sequence BIGINT NOT NULL,
	scheduled_for TIMESTAMP WITH TIME ZONE NOT NULL,
	instance_id UUID NOT NULL,
	epoch BIGINT NOT NULL,
	status VARCHAR(24) NOT NULL,
	created_at TIMESTAMP WITH TIME ZONE NOT NULL,
	started_at TIMESTAMP WITH TIME ZONE,
	finished_at TIMESTAMP WITH TIME ZONE,
	PRIMARY KEY (id),
	CONSTRAINT fk_run_version FOREIGN KEY(check_id, revision) REFERENCES monitoring.check_versions (check_id, revision),
	CONSTRAINT uq_run_sequence UNIQUE (check_id, sequence),
	CONSTRAINT uq_run_occurrence UNIQUE (check_id, generation, scheduled_for),
	CONSTRAINT uq_run_context UNIQUE (id, check_id, revision, sequence),
	CONSTRAINT ck_run_sequence CHECK (generation>0 AND sequence>0 AND epoch>0),
	CONSTRAINT ck_run_status CHECK (status IN ('admitted','running','uncertain','completed','interrupted','skipped_capacity','skipped_overlap')),
	CONSTRAINT ck_run_terminal CHECK ((status IN ('admitted','running','uncertain') AND finished_at IS NULL) OR (status IN ('completed','interrupted','skipped_capacity','skipped_overlap') AND finished_at IS NOT NULL)),
	FOREIGN KEY(instance_id) REFERENCES network_control.instances (id)
)

;


CREATE TABLE monitoring.states (
	check_id UUID NOT NULL,
	revision BIGINT NOT NULL,
	generation BIGINT NOT NULL,
	confirmed_state VARCHAR(12) NOT NULL,
	failure_count INTEGER NOT NULL,
	success_count INTEGER NOT NULL,
	last_processed_sequence BIGINT NOT NULL,
	last_result_id UUID,
	last_eligible_completed_at TIMESTAMP WITH TIME ZONE,
	updated_at TIMESTAMP WITH TIME ZONE NOT NULL,
	PRIMARY KEY (check_id, revision),
	CONSTRAINT fk_state_version FOREIGN KEY(check_id, revision) REFERENCES monitoring.check_versions (check_id, revision),
	CONSTRAINT ck_state_value CHECK (confirmed_state IN ('unknown','up','down')),
	CONSTRAINT ck_state_counters CHECK (generation>0 AND failure_count BETWEEN 0 AND 3 AND success_count BETWEEN 0 AND 2 AND last_processed_sequence>=0 AND (failure_count=0 OR success_count=0))
)

;


CREATE TABLE monitoring.results (
	id UUID NOT NULL,
	run_id UUID NOT NULL,
	operation_id UUID NOT NULL,
	check_id UUID NOT NULL,
	revision BIGINT NOT NULL,
	sequence BIGINT NOT NULL,
	technical_code VARCHAR(32) NOT NULL,
	eligible BOOLEAN NOT NULL,
	success BOOLEAN NOT NULL,
	completed_at TIMESTAMP WITH TIME ZONE NOT NULL,
	duration_ms INTEGER NOT NULL,
	application_reason VARCHAR(40) NOT NULL,
	PRIMARY KEY (id),
	CONSTRAINT fk_result_context FOREIGN KEY(run_id, check_id, revision, sequence) REFERENCES monitoring.runs (id, check_id, revision, sequence),
	CONSTRAINT fk_result_operation FOREIGN KEY(operation_id, run_id) REFERENCES network_control.operations (id, run_id),
	CONSTRAINT uq_result_context UNIQUE (id, check_id, revision),
	CONSTRAINT ck_result_duration CHECK (duration_ms>=0),
	CONSTRAINT ck_result_code CHECK (technical_code IN ('connected','refused','timeout','network_error','local_error','unclassified_error')),
	CONSTRAINT ck_result_classification CHECK (success=(technical_code='connected') AND eligible=(technical_code IN ('connected','refused','timeout','network_error'))),
	UNIQUE (run_id),
	UNIQUE (operation_id)
)

;


CREATE TABLE monitoring.transitions (
	id UUID NOT NULL,
	check_id UUID NOT NULL,
	revision BIGINT NOT NULL,
	result_id UUID NOT NULL,
	before_state VARCHAR(12) NOT NULL,
	after_state VARCHAR(12) NOT NULL,
	occurred_at TIMESTAMP WITH TIME ZONE NOT NULL,
	reason VARCHAR(32) NOT NULL,
	PRIMARY KEY (id),
	CONSTRAINT fk_transition_result FOREIGN KEY(result_id, check_id, revision) REFERENCES monitoring.results (id, check_id, revision),
	CONSTRAINT ck_transition_change CHECK (before_state IN ('unknown','up','down') AND after_state IN ('up','down') AND before_state<>after_state),
	UNIQUE (result_id)
)

;

ALTER TABLE monitoring.checks ADD CONSTRAINT fk_check_current_revision FOREIGN KEY(id, current_revision) REFERENCES monitoring.check_versions (check_id, revision) DEFERRABLE INITIALLY DEFERRED;

CREATE INDEX ix_check_resource ON monitoring.checks (resource_id, id);

CREATE INDEX ix_schedule_due ON monitoring.schedule (next_due_at, check_id);

ALTER TABLE network_control.operations ADD CONSTRAINT fk_operation_run FOREIGN KEY(run_id) REFERENCES monitoring.runs (id);

CREATE INDEX ix_operation_identifier ON network_control.operations (identifier_id, status);

CREATE UNIQUE INDEX uq_operation_active_endpoint ON network_control.operations (namespace, target_ipv4, port) WHERE status IN ('reserved','in_flight','uncertain');

CREATE UNIQUE INDEX uq_operation_active_slot ON network_control.operations (slot_no) WHERE status IN ('reserved','in_flight','uncertain');

CREATE UNIQUE INDEX uq_run_active_check ON monitoring.runs (check_id) WHERE status IN ('admitted','running','uncertain');

ALTER TABLE monitoring.states ADD CONSTRAINT fk_state_result FOREIGN KEY(last_result_id, check_id, revision) REFERENCES monitoring.results (id, check_id, revision);

CREATE INDEX ix_result_history ON monitoring.results (check_id, completed_at, id);

CREATE INDEX ix_transition_history ON monitoring.transitions (check_id, occurred_at, id);
