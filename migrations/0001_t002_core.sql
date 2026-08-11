BEGIN;

CREATE SCHEMA IF NOT EXISTS invst_core;
CREATE SCHEMA IF NOT EXISTS invst_agent;
CREATE SCHEMA IF NOT EXISTS invst_query;
CREATE SCHEMA IF NOT EXISTS invst_asset;
CREATE SCHEMA IF NOT EXISTS invst_projection;
CREATE SCHEMA IF NOT EXISTS invst_audit;

CREATE TABLE IF NOT EXISTS invst_core.schema_migration (
    version text PRIMARY KEY,
    digest char(64) NOT NULL CHECK (digest ~ '^[0-9a-f]{64}$'),
    applied_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS invst_core.deployment (
    deployment_id uuid PRIMARY KEY,
    logical_tenant_key text NOT NULL UNIQUE,
    status text NOT NULL CHECK (status IN ('ACTIVE', 'SUSPENDED')),
    kek_ref text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now()
);
CREATE UNIQUE INDEX IF NOT EXISTS deployment_one_active
    ON invst_core.deployment ((status)) WHERE status = 'ACTIVE';

CREATE TABLE IF NOT EXISTS invst_asset.capability_snapshot (
    capability_snapshot_id uuid PRIMARY KEY,
    deployment_id uuid NOT NULL REFERENCES invst_core.deployment,
    mcp_identity text NOT NULL,
    mcp_version text NOT NULL,
    schema_fingerprint char(64) NOT NULL CHECK (schema_fingerprint ~ '^[0-9a-f]{64}$'),
    permission_fingerprint char(64) NOT NULL CHECK (permission_fingerprint ~ '^[0-9a-f]{64}$'),
    tool_index_json jsonb NOT NULL,
    captured_at timestamptz NOT NULL,
    expires_at timestamptz NOT NULL CHECK (expires_at > captured_at),
    status text NOT NULL CHECK (status IN ('CURRENT', 'SUPERSEDED', 'INVALID')),
    UNIQUE (deployment_id, schema_fingerprint)
);

CREATE TABLE IF NOT EXISTS invst_asset.data_source_instance (
    data_source_instance_id uuid PRIMARY KEY,
    deployment_id uuid NOT NULL REFERENCES invst_core.deployment,
    capability_snapshot_id uuid NOT NULL REFERENCES invst_asset.capability_snapshot,
    mcp_identity text NOT NULL,
    mcp_version text NOT NULL,
    connection_profile_ref text NOT NULL,
    permission_fingerprint char(64) NOT NULL CHECK (permission_fingerprint ~ '^[0-9a-f]{64}$'),
    retention_bounds jsonb NOT NULL,
    rate_limit_profile jsonb NOT NULL,
    status text NOT NULL CHECK (status IN ('ACTIVE', 'DEGRADED', 'DISABLED')),
    UNIQUE (deployment_id, data_source_instance_id)
);

CREATE TABLE IF NOT EXISTS invst_asset.approved_asset_bundle_version (
    asset_bundle_version_id uuid PRIMARY KEY,
    deployment_id uuid NOT NULL REFERENCES invst_core.deployment,
    source_candidate_id uuid,
    approved_candidate_digest char(64) NOT NULL
        CHECK (approved_candidate_digest ~ '^[0-9a-f]{64}$'),
    adapter_json jsonb NOT NULL,
    strategy_json jsonb NOT NULL,
    combination_json jsonb NOT NULL,
    capability_compatibility_json jsonb NOT NULL,
    version text NOT NULL,
    strategy_version_ref text NOT NULL,
    approved_by_decision_id uuid,
    approved_at timestamptz NOT NULL,
    status text NOT NULL CHECK (status IN ('APPROVED', 'REVOKED')),
    UNIQUE (deployment_id, version)
);

CREATE TABLE IF NOT EXISTS invst_agent.autonomy_policy_version (
    autonomy_policy_version_id uuid PRIMARY KEY,
    deployment_id uuid NOT NULL REFERENCES invst_core.deployment,
    version text NOT NULL,
    allowed_actions_by_phase jsonb NOT NULL,
    phase_contract_versions jsonb NOT NULL,
    model_profile_ref text NOT NULL,
    prompt_bundle_ref text NOT NULL,
    max_model_steps integer NOT NULL CHECK (max_model_steps > 0),
    max_tool_calls integer NOT NULL CHECK (max_tool_calls > 0),
    max_tokens integer NOT NULL CHECK (max_tokens > 0),
    max_wall_time_ms integer NOT NULL CHECK (max_wall_time_ms > 0),
    human_gate_policy jsonb NOT NULL,
    content_digest char(64) NOT NULL UNIQUE CHECK (content_digest ~ '^[0-9a-f]{64}$'),
    status text NOT NULL CHECK (status IN ('ACTIVE', 'RETIRED')),
    created_at timestamptz NOT NULL DEFAULT now(),
    approved_by text NOT NULL,
    UNIQUE (deployment_id, version)
);

CREATE TABLE IF NOT EXISTS invst_core.case_record (
    case_id uuid PRIMARY KEY,
    deployment_id uuid NOT NULL REFERENCES invst_core.deployment,
    alert_external_ref text NOT NULL,
    alert_source_instance_id uuid NOT NULL REFERENCES invst_asset.data_source_instance,
    asset_mode text NOT NULL CHECK (asset_mode IN ('APPROVED', 'CANDIDATE')),
    asset_bundle_version_id uuid REFERENCES invst_asset.approved_asset_bundle_version,
    candidate_id uuid,
    initial_capability_snapshot_id uuid NOT NULL REFERENCES invst_asset.capability_snapshot,
    autonomy_policy_version_id uuid NOT NULL REFERENCES invst_agent.autonomy_policy_version,
    allowed_time_start timestamptz NOT NULL,
    allowed_time_end timestamptz NOT NULL CHECK (allowed_time_end >= allowed_time_start),
    lifecycle_status text NOT NULL
        CHECK (lifecycle_status IN ('CREATED', 'RUNNING', 'WAITING_EXTERNAL', 'WAITING_HUMAN', 'TERMINAL')),
    sop_phase text NOT NULL
        CHECK (sop_phase IN ('BOOTSTRAP', 'ADAPTING', 'PLANNING', 'QUERYING', 'REVIEWING', 'CONCLUDING', 'VERIFYING', 'TERMINAL')),
    investigation_result text CHECK (investigation_result IN ('SUCCEEDED', 'INCONCLUSIVE', 'BLOCKED')),
    state_version bigint NOT NULL DEFAULT 0 CHECK (state_version >= 0),
    waiting_reason text,
    waiting_ref text,
    external_action_status text NOT NULL
        CHECK (external_action_status IN ('NOT_REQUIRED', 'PENDING', 'ESCALATED', 'REJECTED', 'UNKNOWN', 'FAILED')),
    current_commit_id uuid,
    current_commit_seq bigint NOT NULL DEFAULT 0 CHECK (current_commit_seq >= 0),
    block_scope text CHECK (block_scope IN ('ATTEMPT_LOCAL', 'ACTION_LOCAL', 'CAPABILITY_SCOPED', 'CASE_SCOPED', 'SYSTEM_CONSISTENCY')),
    terminal_reason_code text,
    created_at timestamptz NOT NULL DEFAULT now(),
    terminal_at timestamptz,
    UNIQUE (deployment_id, alert_source_instance_id, alert_external_ref),
    CHECK (
        (asset_mode = 'APPROVED' AND asset_bundle_version_id IS NOT NULL AND candidate_id IS NULL)
        OR (asset_mode = 'CANDIDATE' AND candidate_id IS NOT NULL AND asset_bundle_version_id IS NULL)
    )
);

CREATE TABLE IF NOT EXISTS invst_agent.agent_dispatch (
    dispatch_id uuid PRIMARY KEY,
    deployment_id uuid NOT NULL REFERENCES invst_core.deployment,
    case_id uuid NOT NULL UNIQUE REFERENCES invst_core.case_record,
    task_id uuid NOT NULL UNIQUE,
    main_thread_id text NOT NULL,
    subagent_thread_id uuid NOT NULL UNIQUE,
    subagent_graph_id text NOT NULL,
    start_effect_key char(64) NOT NULL UNIQUE CHECK (start_effect_key ~ '^[0-9a-f]{64}$'),
    request_digest char(64) NOT NULL CHECK (request_digest ~ '^[0-9a-f]{64}$'),
    runtime_status text NOT NULL CHECK (runtime_status IN ('QUEUED', 'RUNNING', 'WAITING', 'TERMINAL', 'FAILED')),
    created_at timestamptz NOT NULL DEFAULT now(),
    last_wakeup_at timestamptz,
    terminal_at timestamptz
);

CREATE TABLE IF NOT EXISTS invst_agent.wakeup_event (
    event_id uuid PRIMARY KEY,
    case_id uuid NOT NULL REFERENCES invst_core.case_record,
    dispatch_id uuid NOT NULL REFERENCES invst_agent.agent_dispatch,
    kind text NOT NULL CHECK (kind IN ('CASE_STARTED', 'ROUND_BARRIER', 'APPROVAL', 'RETRY', 'ACTIVATION_BUDGET', 'RECOVERY')),
    source_ref text NOT NULL,
    source_state_version bigint NOT NULL CHECK (source_state_version >= 0),
    dedupe_key text NOT NULL UNIQUE,
    state text NOT NULL CHECK (state IN ('PENDING', 'LEASED', 'CONSUMED', 'DEAD')),
    attempts integer NOT NULL DEFAULT 0 CHECK (attempts >= 0),
    max_attempts integer NOT NULL CHECK (max_attempts > 0 AND attempts <= max_attempts),
    lease_token text,
    lease_expires_at timestamptz,
    created_at timestamptz NOT NULL DEFAULT now(),
    consumed_at timestamptz
);
CREATE INDEX IF NOT EXISTS wakeup_claim_idx
    ON invst_agent.wakeup_event (state, lease_expires_at, created_at)
    WHERE state IN ('PENDING', 'LEASED');

CREATE TABLE IF NOT EXISTS invst_agent.agent_activation (
    activation_id uuid PRIMARY KEY,
    dispatch_id uuid NOT NULL REFERENCES invst_agent.agent_dispatch,
    case_id uuid NOT NULL REFERENCES invst_core.case_record,
    subagent_thread_id uuid NOT NULL,
    trigger_event_id uuid REFERENCES invst_agent.wakeup_event,
    input_state_version bigint NOT NULL CHECK (input_state_version >= 0),
    output_state_version bigint CHECK (output_state_version >= 0),
    input_phase text NOT NULL,
    output_phase text,
    state text NOT NULL CHECK (state IN ('CREATED', 'LEASED', 'RUNNING', 'YIELDED', 'COMPLETED', 'FAILED', 'SUPERSEDED')),
    lease_owner text,
    lease_token text,
    lease_expires_at timestamptz,
    budget_json jsonb NOT NULL,
    usage_json jsonb NOT NULL,
    yield_reason text CHECK (yield_reason IN ('WAITING_EXTERNAL', 'WAITING_HUMAN', 'ACTIVATION_BUDGET', 'MODEL_STOPPED', 'STALE_STATE', 'LEASE_LOST')),
    checkpoint_ref text,
    working_summary_digest char(64) CHECK (working_summary_digest ~ '^[0-9a-f]{64}$'),
    error_scope text,
    error_code text,
    started_at timestamptz,
    ended_at timestamptz
);
CREATE UNIQUE INDEX IF NOT EXISTS agent_activation_one_writer
    ON invst_agent.agent_activation (case_id) WHERE state IN ('LEASED', 'RUNNING');
CREATE INDEX IF NOT EXISTS agent_activation_case_started
    ON invst_agent.agent_activation (case_id, started_at);

CREATE TABLE IF NOT EXISTS invst_agent.sop_decision (
    sop_decision_id uuid PRIMARY KEY,
    case_id uuid NOT NULL REFERENCES invst_core.case_record,
    activation_id uuid NOT NULL REFERENCES invst_agent.agent_activation,
    tool_call_id text NOT NULL,
    input_state_version bigint NOT NULL CHECK (input_state_version >= 0),
    input_phase text NOT NULL,
    semantic_action text NOT NULL,
    payload_ref text NOT NULL,
    payload_digest char(64) NOT NULL CHECK (payload_digest ~ '^[0-9a-f]{64}$'),
    rationale text NOT NULL,
    result text NOT NULL CHECK (result IN ('ACCEPTED', 'REJECTED', 'SUPERSEDED')),
    output_state_version bigint,
    effect_key text UNIQUE,
    effect_refs jsonb NOT NULL,
    error_scope text,
    error_code text,
    created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS sop_decision_case_version
    ON invst_agent.sop_decision (case_id, input_state_version);

CREATE TABLE IF NOT EXISTS invst_core.round_record (
    round_id uuid PRIMARY KEY,
    case_id uuid NOT NULL REFERENCES invst_core.case_record,
    round_no integer NOT NULL CHECK (round_no > 0),
    input_commit_id uuid NOT NULL,
    state text NOT NULL CHECK (state IN ('PLANNING', 'COMPILING', 'ACTIONS_PENDING', 'EVIDENCE_REVIEW', 'READY_TO_COMMIT', 'COMMITTED', 'ABORTED', 'BLOCKED')),
    action_set_digest char(64) CHECK (action_set_digest ~ '^[0-9a-f]{64}$'),
    output_commit_id uuid,
    error_scope text,
    error_code text,
    started_at timestamptz NOT NULL DEFAULT now(),
    ended_at timestamptz,
    UNIQUE (case_id, round_no)
);

CREATE TABLE IF NOT EXISTS invst_query.query_action (
    action_id uuid PRIMARY KEY,
    case_id uuid NOT NULL REFERENCES invst_core.case_record,
    round_id uuid NOT NULL REFERENCES invst_core.round_record,
    logical_idempotency_key text NOT NULL UNIQUE,
    query_plan_json jsonb NOT NULL,
    plan_digest char(64) NOT NULL CHECK (plan_digest ~ '^[0-9a-f]{64}$'),
    schema_fingerprint char(64) NOT NULL CHECK (schema_fingerprint ~ '^[0-9a-f]{64}$'),
    state text NOT NULL CHECK (state IN ('RESERVED', 'READY', 'LEASED', 'SUCCEEDED', 'EMPTY', 'FAILED', 'BLOCKED', 'CANCELLED')),
    canonical_receipt_id uuid,
    lease_owner text,
    lease_token text,
    lease_expires_at timestamptz,
    attempt_count integer NOT NULL DEFAULT 0 CHECK (attempt_count >= 0),
    max_attempts integer NOT NULL CHECK (max_attempts > 0 AND attempt_count <= max_attempts),
    error_scope text,
    error_code text,
    created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS query_action_claim_idx
    ON invst_query.query_action (state, lease_expires_at, created_at)
    WHERE state IN ('READY', 'LEASED');

CREATE TABLE IF NOT EXISTS invst_query.query_attempt (
    attempt_id uuid PRIMARY KEY,
    action_id uuid NOT NULL REFERENCES invst_query.query_action,
    attempt_no integer NOT NULL CHECK (attempt_no > 0),
    lease_token text NOT NULL,
    state text NOT NULL CHECK (state IN ('CREATED', 'CALLING', 'RECEIPT_STORED', 'SUCCEEDED', 'FAILED', 'UNKNOWN', 'DUPLICATE_SUCCESS')),
    provider_request_id text,
    call_started_at timestamptz,
    call_finished_at timestamptz,
    actual_calls bigint NOT NULL DEFAULT 0 CHECK (actual_calls >= 0),
    actual_rows bigint NOT NULL DEFAULT 0 CHECK (actual_rows >= 0),
    actual_bytes bigint NOT NULL DEFAULT 0 CHECK (actual_bytes >= 0),
    actual_cost_units bigint NOT NULL DEFAULT 0 CHECK (actual_cost_units >= 0),
    receipt_id uuid,
    error_scope text,
    error_code text,
    provider_error_digest char(64),
    UNIQUE (action_id, attempt_no)
);

CREATE TABLE IF NOT EXISTS invst_query.raw_object_metadata (
    raw_object_id uuid PRIMARY KEY,
    deployment_id uuid NOT NULL REFERENCES invst_core.deployment,
    data_source_instance_id uuid NOT NULL REFERENCES invst_asset.data_source_instance,
    case_id uuid NOT NULL REFERENCES invst_core.case_record,
    attempt_id uuid NOT NULL UNIQUE REFERENCES invst_query.query_attempt,
    internal_object_locator text NOT NULL,
    ciphertext_sha256 char(64) NOT NULL CHECK (ciphertext_sha256 ~ '^[0-9a-f]{64}$'),
    plaintext_sha256 char(64) NOT NULL CHECK (plaintext_sha256 ~ '^[0-9a-f]{64}$'),
    size_bytes bigint NOT NULL CHECK (size_bytes >= 0),
    media_type text NOT NULL,
    wrapped_dek text NOT NULL,
    kek_ref text NOT NULL,
    encryption_algorithm text NOT NULL,
    status text NOT NULL CHECK (status IN ('STORED', 'DELETE_PENDING', 'DELETED')),
    stored_at timestamptz NOT NULL,
    deleted_at timestamptz
);

CREATE TABLE IF NOT EXISTS invst_query.receipt (
    receipt_id uuid PRIMARY KEY,
    attempt_id uuid NOT NULL UNIQUE REFERENCES invst_query.query_attempt,
    raw_object_id uuid NOT NULL UNIQUE REFERENCES invst_query.raw_object_metadata,
    case_id uuid NOT NULL REFERENCES invst_core.case_record,
    content_sha256 char(64) NOT NULL CHECK (content_sha256 ~ '^[0-9a-f]{64}$'),
    schema_fingerprint char(64) NOT NULL CHECK (schema_fingerprint ~ '^[0-9a-f]{64}$'),
    collection_scope_json jsonb NOT NULL,
    record_count bigint NOT NULL CHECK (record_count >= 0),
    byte_count bigint NOT NULL CHECK (byte_count >= 0),
    record_index_json jsonb NOT NULL,
    validation_status text NOT NULL CHECK (validation_status IN ('VALID', 'INVALID')),
    created_at timestamptz NOT NULL DEFAULT now()
);
ALTER TABLE invst_query.query_action
    DROP CONSTRAINT IF EXISTS query_action_canonical_receipt_fk;
ALTER TABLE invst_query.query_action
    ADD CONSTRAINT query_action_canonical_receipt_fk
    FOREIGN KEY (canonical_receipt_id) REFERENCES invst_query.receipt;

CREATE TABLE IF NOT EXISTS invst_core.case_commit (
    commit_id uuid PRIMARY KEY,
    case_id uuid NOT NULL REFERENCES invst_core.case_record,
    commit_seq bigint NOT NULL CHECK (commit_seq >= 0),
    parent_commit_id uuid REFERENCES invst_core.case_commit,
    round_id uuid UNIQUE REFERENCES invst_core.round_record,
    tree_version bigint NOT NULL CHECK (tree_version >= 0),
    graph_version bigint NOT NULL CHECK (graph_version >= 0),
    change_set_digest char(64) NOT NULL CHECK (change_set_digest ~ '^[0-9a-f]{64}$'),
    action_set_digest char(64) NOT NULL CHECK (action_set_digest ~ '^[0-9a-f]{64}$'),
    effect_key text NOT NULL UNIQUE,
    committed_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (case_id, commit_seq),
    UNIQUE (case_id, tree_version),
    UNIQUE (case_id, graph_version)
);
ALTER TABLE invst_core.case_record
    DROP CONSTRAINT IF EXISTS case_record_current_commit_fk;
ALTER TABLE invst_core.case_record
    ADD CONSTRAINT case_record_current_commit_fk
    FOREIGN KEY (current_commit_id) REFERENCES invst_core.case_commit DEFERRABLE INITIALLY DEFERRED;

CREATE TABLE IF NOT EXISTS invst_core.investigation_tree_version (
    case_id uuid NOT NULL REFERENCES invst_core.case_record,
    tree_version bigint NOT NULL,
    commit_id uuid NOT NULL UNIQUE REFERENCES invst_core.case_commit,
    commit_seq bigint NOT NULL,
    tree_document jsonb NOT NULL,
    document_digest char(64) NOT NULL CHECK (document_digest ~ '^[0-9a-f]{64}$'),
    PRIMARY KEY (case_id, tree_version)
);

CREATE TABLE IF NOT EXISTS invst_core.evidence_graph_version (
    case_id uuid NOT NULL REFERENCES invst_core.case_record,
    graph_version bigint NOT NULL,
    commit_id uuid NOT NULL UNIQUE REFERENCES invst_core.case_commit,
    commit_seq bigint NOT NULL,
    entity_count bigint NOT NULL CHECK (entity_count >= 0),
    relation_count bigint NOT NULL CHECK (relation_count >= 0),
    fact_count bigint NOT NULL CHECK (fact_count >= 0),
    digest char(64) NOT NULL CHECK (digest ~ '^[0-9a-f]{64}$'),
    PRIMARY KEY (case_id, graph_version)
);

CREATE TABLE IF NOT EXISTS invst_core.evidence_entity (
    entity_id uuid PRIMARY KEY,
    case_id uuid NOT NULL REFERENCES invst_core.case_record,
    deployment_id uuid NOT NULL REFERENCES invst_core.deployment,
    entity_type text NOT NULL,
    display_value text NOT NULL,
    canonical_key_digest char(64) NOT NULL CHECK (canonical_key_digest ~ '^[0-9a-f]{64}$'),
    first_commit_seq bigint NOT NULL CHECK (first_commit_seq >= 0),
    UNIQUE (case_id, entity_type, canonical_key_digest)
);

CREATE TABLE IF NOT EXISTS invst_core.observed_fact (
    fact_id uuid PRIMARY KEY,
    case_id uuid NOT NULL REFERENCES invst_core.case_record,
    fact_type text NOT NULL,
    event_time timestamptz NOT NULL,
    normalized_payload jsonb NOT NULL,
    admitted_commit_id uuid NOT NULL REFERENCES invst_core.case_commit,
    receipt_id uuid NOT NULL REFERENCES invst_query.receipt,
    asset_source_mode text NOT NULL CHECK (asset_source_mode IN ('APPROVED', 'CANDIDATE')),
    asset_source_ref text NOT NULL
);
CREATE INDEX IF NOT EXISTS observed_fact_case_time
    ON invst_core.observed_fact (case_id, event_time, fact_type);

CREATE TABLE IF NOT EXISTS invst_core.observed_fact_binding (
    fact_id uuid NOT NULL REFERENCES invst_core.observed_fact,
    binding_index integer NOT NULL CHECK (binding_index >= 0),
    field_name text NOT NULL,
    receipt_id uuid NOT NULL REFERENCES invst_query.receipt,
    record_selector text NOT NULL,
    field_path text NOT NULL,
    raw_value_digest char(64) NOT NULL CHECK (raw_value_digest ~ '^[0-9a-f]{64}$'),
    PRIMARY KEY (fact_id, binding_index)
);
CREATE INDEX IF NOT EXISTS observed_fact_binding_receipt_selector
    ON invst_core.observed_fact_binding (receipt_id, record_selector);

CREATE TABLE IF NOT EXISTS invst_core.evidence_relation (
    relation_id uuid PRIMARY KEY,
    case_id uuid NOT NULL REFERENCES invst_core.case_record,
    from_entity_id uuid NOT NULL REFERENCES invst_core.evidence_entity,
    to_entity_id uuid NOT NULL REFERENCES invst_core.evidence_entity,
    relation_type text NOT NULL,
    first_commit_seq bigint NOT NULL CHECK (first_commit_seq >= 0),
    UNIQUE (case_id, from_entity_id, to_entity_id, relation_type)
);

CREATE TABLE IF NOT EXISTS invst_core.relation_fact_support (
    relation_id uuid NOT NULL REFERENCES invst_core.evidence_relation,
    observed_fact_id uuid NOT NULL REFERENCES invst_core.observed_fact,
    PRIMARY KEY (relation_id, observed_fact_id)
);

CREATE TABLE IF NOT EXISTS invst_core.external_claim (
    external_claim_id uuid PRIMARY KEY,
    case_id uuid NOT NULL REFERENCES invst_core.case_record,
    claim_type text NOT NULL,
    source_ref text NOT NULL,
    first_commit_id uuid NOT NULL REFERENCES invst_core.case_commit,
    claim_payload jsonb NOT NULL
);

CREATE TABLE IF NOT EXISTS invst_projection.graph_projection_outbox (
    outbox_id uuid PRIMARY KEY,
    case_id uuid NOT NULL REFERENCES invst_core.case_record,
    commit_id uuid NOT NULL UNIQUE REFERENCES invst_core.case_commit,
    commit_seq bigint NOT NULL,
    payload_digest char(64) NOT NULL CHECK (payload_digest ~ '^[0-9a-f]{64}$'),
    state text NOT NULL CHECK (state IN ('PENDING', 'LEASED', 'PROJECTED', 'FAILED')),
    attempts integer NOT NULL DEFAULT 0 CHECK (attempts >= 0),
    lease_token text,
    lease_expires_at timestamptz,
    error_code text,
    created_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS invst_core.conclusion_proof (
    proof_id uuid PRIMARY KEY,
    case_id uuid NOT NULL REFERENCES invst_core.case_record,
    commit_id uuid NOT NULL REFERENCES invst_core.case_commit,
    strategy_version_ref text NOT NULL,
    valid boolean NOT NULL,
    failure_codes jsonb NOT NULL,
    observed_fact_ids jsonb NOT NULL,
    receipt_ids jsonb NOT NULL,
    proof_digest char(64) NOT NULL CHECK (proof_digest ~ '^[0-9a-f]{64}$'),
    verifier_version text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS invst_core.case_outcome_effect (
    effect_id uuid PRIMARY KEY,
    case_id uuid NOT NULL REFERENCES invst_core.case_record,
    proof_id uuid NOT NULL REFERENCES invst_core.conclusion_proof,
    effect_type text NOT NULL CHECK (effect_type = 'ESCALATE_ALERT'),
    effect_key text NOT NULL UNIQUE,
    external_idempotency_key char(64) NOT NULL UNIQUE
        CHECK (external_idempotency_key ~ '^[0-9a-f]{64}$'),
    state text NOT NULL CHECK (state IN ('PENDING', 'SENT', 'CONFIRMED', 'UNKNOWN', 'FAILED', 'REJECTED')),
    provider_ref text,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS invst_core.case_report (
    case_id uuid PRIMARY KEY REFERENCES invst_core.case_record,
    task_id uuid NOT NULL UNIQUE,
    proof_id uuid NOT NULL REFERENCES invst_core.conclusion_proof,
    report_json jsonb NOT NULL,
    report_digest char(64) NOT NULL CHECK (report_digest ~ '^[0-9a-f]{64}$'),
    generated_at timestamptz NOT NULL
);

COMMIT;
