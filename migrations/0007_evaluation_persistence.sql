BEGIN;

CREATE SCHEMA IF NOT EXISTS invst_evaluation;

CREATE TABLE IF NOT EXISTS invst_evaluation.provider_baseline_version (
    provider_baseline_ref text PRIMARY KEY,
    provider_id text NOT NULL,
    dataset_id text NOT NULL,
    dataset_version text NOT NULL,
    catalog_version text NOT NULL,
    query_contract_version text NOT NULL,
    catalog_digest char(64) NOT NULL CHECK (catalog_digest ~ '^[0-9a-f]{64}$'),
    capability_snapshot_ref uuid NOT NULL,
    query_capability_refs jsonb NOT NULL,
    scope_semantics_version text NOT NULL,
    provenance_refs jsonb NOT NULL,
    read_only boolean NOT NULL CHECK (read_only),
    status text NOT NULL CHECK (status IN ('DEPLOYED', 'RETIRED')),
    content_digest char(64) NOT NULL UNIQUE CHECK (content_digest ~ '^[0-9a-f]{64}$'),
    created_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS invst_evaluation.provider_alert_descriptor (
    provider_baseline_ref text NOT NULL
        REFERENCES invst_evaluation.provider_baseline_version,
    alert_ref text NOT NULL,
    alert_version text NOT NULL,
    descriptor_digest char(64) NOT NULL CHECK (descriptor_digest ~ '^[0-9a-f]{64}$'),
    source_instance_ref uuid NOT NULL,
    status text NOT NULL,
    severity text NOT NULL,
    external_claim_json jsonb NOT NULL,
    allowed_time_start timestamptz NOT NULL,
    allowed_time_end timestamptz NOT NULL
        CHECK (allowed_time_end >= allowed_time_start),
    initial_entities_json jsonb NOT NULL,
    allowed_data_source_refs_json jsonb NOT NULL,
    allowed_capability_refs_json jsonb NOT NULL,
    allowed_fields_json jsonb NOT NULL,
    known_coverage_limits_json jsonb NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (provider_baseline_ref, alert_ref, alert_version),
    UNIQUE (provider_baseline_ref, alert_ref, descriptor_digest)
);

CREATE TABLE IF NOT EXISTS invst_evaluation.evaluation_run (
    evaluation_run_id uuid PRIMARY KEY,
    task_id uuid NOT NULL UNIQUE,
    case_id uuid NOT NULL UNIQUE,
    subagent_thread_id uuid NOT NULL UNIQUE,
    provider_baseline_ref text NOT NULL
        REFERENCES invst_evaluation.provider_baseline_version,
    alert_ref text NOT NULL,
    alert_descriptor_digest char(64) NOT NULL
        CHECK (alert_descriptor_digest ~ '^[0-9a-f]{64}$'),
    mode text NOT NULL CHECK (
        mode IN ('PROVIDER_BACKED', 'OFFLINE_PROTOCOL_REGRESSION', 'HISTORICAL_REPLAY')
    ),
    model_provider text NOT NULL,
    model_id text NOT NULL,
    model_revision text,
    prompt_bundle_ref text NOT NULL,
    autonomy_policy_version_ref text NOT NULL,
    asset_ref_json jsonb NOT NULL,
    capability_snapshot_ref uuid NOT NULL,
    budget_config_json jsonb NOT NULL,
    budget_config_digest char(64) NOT NULL CHECK (budget_config_digest ~ '^[0-9a-f]{64}$'),
    sampling_config_json jsonb NOT NULL,
    sampling_config_digest char(64) NOT NULL
        CHECK (sampling_config_digest ~ '^[0-9a-f]{64}$'),
    configuration_digest char(64) NOT NULL CHECK (configuration_digest ~ '^[0-9a-f]{64}$'),
    start_idempotency_digest char(64) NOT NULL UNIQUE
        CHECK (start_idempotency_digest ~ '^[0-9a-f]{64}$'),
    start_request_digest char(64) NOT NULL CHECK (start_request_digest ~ '^[0-9a-f]{64}$'),
    state text NOT NULL CHECK (state IN ('CREATED', 'RUNNING', 'TERMINAL', 'FAILED', 'INVALID')),
    created_at timestamptz NOT NULL,
    started_at timestamptz,
    ended_at timestamptz,
    FOREIGN KEY (provider_baseline_ref, alert_ref, alert_descriptor_digest)
        REFERENCES invst_evaluation.provider_alert_descriptor
            (provider_baseline_ref, alert_ref, descriptor_digest),
    CHECK (started_at IS NULL OR started_at >= created_at),
    CHECK (ended_at IS NULL OR (started_at IS NOT NULL AND ended_at >= started_at))
);
CREATE INDEX IF NOT EXISTS evaluation_run_alert_created
    ON invst_evaluation.evaluation_run (provider_baseline_ref, alert_ref, created_at);

CREATE TABLE IF NOT EXISTS invst_evaluation.evaluation_validity (
    evaluation_run_id uuid PRIMARY KEY
        REFERENCES invst_evaluation.evaluation_run ON DELETE RESTRICT,
    status text NOT NULL CHECK (status IN ('PENDING', 'VALID', 'INVALID')),
    provider_backed boolean NOT NULL,
    valid_model_invocation_count bigint NOT NULL DEFAULT 0
        CHECK (valid_model_invocation_count >= 0),
    offline_fallback_used boolean NOT NULL DEFAULT false,
    hidden_truth_exposed boolean NOT NULL DEFAULT false,
    configuration_digest_matches boolean NOT NULL DEFAULT true,
    eligible_for_capability_metrics boolean NOT NULL DEFAULT false,
    reason_codes_json jsonb NOT NULL,
    updated_at timestamptz NOT NULL DEFAULT now(),
    CHECK (status = 'VALID' OR NOT eligible_for_capability_metrics),
    CHECK (status <> 'INVALID' OR jsonb_array_length(reason_codes_json) > 0),
    CHECK (
        status <> 'VALID' OR (
            provider_backed AND valid_model_invocation_count > 0
            AND NOT offline_fallback_used AND NOT hidden_truth_exposed
            AND configuration_digest_matches AND eligible_for_capability_metrics
            AND jsonb_array_length(reason_codes_json) = 0
        )
    )
);

CREATE TABLE IF NOT EXISTS invst_evaluation.case_event_cursor (
    case_id uuid PRIMARY KEY,
    evaluation_run_id uuid NOT NULL UNIQUE
        REFERENCES invst_evaluation.evaluation_run ON DELETE RESTRICT,
    next_sequence bigint NOT NULL DEFAULT 1 CHECK (next_sequence >= 1),
    UNIQUE (case_id, evaluation_run_id)
);

-- Canonical mutations first land in a payload-free source outbox.  Python materializes
-- the public CaseEvent contract, including its sha256 digest, in source order.
CREATE TABLE IF NOT EXISTS invst_evaluation.case_event_source (
    source_id bigserial PRIMARY KEY,
    evaluation_run_id uuid NOT NULL REFERENCES invst_evaluation.evaluation_run,
    case_id uuid NOT NULL,
    kind text NOT NULL CHECK (kind IN (
        'CASE_CREATED', 'ACTIVATION', 'SOP_DECISION', 'ROUND', 'QUERY_ACTION',
        'QUERY_ATTEMPT', 'RECEIPT', 'WAKEUP', 'EVIDENCE_REVIEW',
        'TREE_GRAPH_COMMIT', 'CONCLUSION_ATTEMPT', 'REPORT', 'WAITING', 'ERROR'
    )),
    occurred_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    state_version bigint NOT NULL CHECK (state_version >= 0),
    commit_id uuid,
    phase text,
    lifecycle_status text,
    subject_ref text NOT NULL,
    related_refs_json jsonb NOT NULL DEFAULT '[]'::jsonb,
    status_code text,
    idempotency_key text NOT NULL,
    FOREIGN KEY (case_id, evaluation_run_id)
        REFERENCES invst_evaluation.case_event_cursor (case_id, evaluation_run_id),
    UNIQUE (case_id, idempotency_key)
);
CREATE INDEX IF NOT EXISTS case_event_source_case_order
    ON invst_evaluation.case_event_source (case_id, source_id);

CREATE TABLE IF NOT EXISTS invst_evaluation.case_event (
    event_id uuid PRIMARY KEY,
    source_id bigint UNIQUE REFERENCES invst_evaluation.case_event_source,
    evaluation_run_id uuid NOT NULL REFERENCES invst_evaluation.evaluation_run,
    case_id uuid NOT NULL,
    sequence bigint NOT NULL CHECK (sequence >= 1),
    kind text NOT NULL CHECK (kind IN (
        'CASE_CREATED', 'ACTIVATION', 'SOP_DECISION', 'ROUND', 'QUERY_ACTION',
        'QUERY_ATTEMPT', 'RECEIPT', 'WAKEUP', 'EVIDENCE_REVIEW',
        'TREE_GRAPH_COMMIT', 'CONCLUSION_ATTEMPT', 'REPORT', 'WAITING', 'ERROR'
    )),
    occurred_at timestamptz NOT NULL,
    state_version bigint NOT NULL CHECK (state_version >= 0),
    commit_id uuid,
    phase text,
    lifecycle_status text,
    subject_ref text NOT NULL,
    related_refs_json jsonb NOT NULL,
    status_code text,
    event_digest char(64) NOT NULL CHECK (event_digest ~ '^[0-9a-f]{64}$'),
    idempotency_key text NOT NULL,
    FOREIGN KEY (case_id, evaluation_run_id)
        REFERENCES invst_evaluation.case_event_cursor (case_id, evaluation_run_id),
    UNIQUE (case_id, sequence),
    UNIQUE (case_id, idempotency_key)
);
CREATE INDEX IF NOT EXISTS case_event_resume
    ON invst_evaluation.case_event (case_id, sequence);

-- v0.3 treated an alert as the idempotency boundary.  Provider-backed evaluations use
-- an explicit start key and must be able to create many independent Cases for one alert.
DO $$
DECLARE
    constraint_to_drop text;
BEGIN
    SELECT conname INTO constraint_to_drop
    FROM pg_constraint
    WHERE conrelid = 'invst_core.case_record'::regclass
      AND contype = 'u'
      AND pg_get_constraintdef(oid) =
          'UNIQUE (deployment_id, alert_source_instance_id, alert_external_ref)';
    IF constraint_to_drop IS NOT NULL THEN
        EXECUTE format(
            'ALTER TABLE invst_core.case_record DROP CONSTRAINT %I',
            constraint_to_drop
        );
    END IF;
END $$;

ALTER TABLE invst_core.case_record
    ADD COLUMN IF NOT EXISTS evaluation_run_id uuid
        REFERENCES invst_evaluation.evaluation_run DEFERRABLE INITIALLY DEFERRED;
ALTER TABLE invst_core.case_record
    ADD COLUMN IF NOT EXISTS provider_baseline_ref text;
ALTER TABLE invst_core.case_record
    ADD COLUMN IF NOT EXISTS alert_descriptor_digest char(64)
        CHECK (alert_descriptor_digest IS NULL OR alert_descriptor_digest ~ '^[0-9a-f]{64}$');
CREATE UNIQUE INDEX IF NOT EXISTS case_record_evaluation_run
    ON invst_core.case_record (evaluation_run_id) WHERE evaluation_run_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS case_record_alert_lookup
    ON invst_core.case_record (deployment_id, alert_source_instance_id, alert_external_ref);

CREATE OR REPLACE FUNCTION invst_evaluation.reject_immutable_mutation()
RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION '% is immutable', TG_TABLE_SCHEMA || '.' || TG_TABLE_NAME;
END;
$$;

DROP TRIGGER IF EXISTS provider_baseline_immutable
    ON invst_evaluation.provider_baseline_version;
CREATE TRIGGER provider_baseline_immutable
    BEFORE UPDATE OR DELETE ON invst_evaluation.provider_baseline_version
    FOR EACH ROW EXECUTE FUNCTION invst_evaluation.reject_immutable_mutation();

DROP TRIGGER IF EXISTS provider_alert_immutable
    ON invst_evaluation.provider_alert_descriptor;
CREATE TRIGGER provider_alert_immutable
    BEFORE UPDATE OR DELETE ON invst_evaluation.provider_alert_descriptor
    FOR EACH ROW EXECUTE FUNCTION invst_evaluation.reject_immutable_mutation();

DROP TRIGGER IF EXISTS case_event_immutable ON invst_evaluation.case_event;
CREATE TRIGGER case_event_immutable
    BEFORE UPDATE OR DELETE ON invst_evaluation.case_event
    FOR EACH ROW EXECUTE FUNCTION invst_evaluation.reject_immutable_mutation();

CREATE OR REPLACE FUNCTION invst_evaluation.protect_evaluation_configuration()
RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF (NEW.evaluation_run_id, NEW.task_id, NEW.case_id, NEW.subagent_thread_id,
        NEW.provider_baseline_ref, NEW.alert_ref, NEW.alert_descriptor_digest,
        NEW.mode, NEW.model_provider, NEW.model_id, NEW.model_revision,
        NEW.prompt_bundle_ref, NEW.autonomy_policy_version_ref, NEW.asset_ref_json,
        NEW.capability_snapshot_ref, NEW.budget_config_json, NEW.budget_config_digest,
        NEW.sampling_config_json, NEW.sampling_config_digest, NEW.configuration_digest,
        NEW.start_idempotency_digest, NEW.start_request_digest, NEW.created_at)
       IS DISTINCT FROM
       (OLD.evaluation_run_id, OLD.task_id, OLD.case_id, OLD.subagent_thread_id,
        OLD.provider_baseline_ref, OLD.alert_ref, OLD.alert_descriptor_digest,
        OLD.mode, OLD.model_provider, OLD.model_id, OLD.model_revision,
        OLD.prompt_bundle_ref, OLD.autonomy_policy_version_ref, OLD.asset_ref_json,
        OLD.capability_snapshot_ref, OLD.budget_config_json, OLD.budget_config_digest,
        OLD.sampling_config_json, OLD.sampling_config_digest, OLD.configuration_digest,
        OLD.start_idempotency_digest, OLD.start_request_digest, OLD.created_at) THEN
        RAISE EXCEPTION 'evaluation run configuration is immutable';
    END IF;
    RETURN NEW;
END;
$$;

DROP TRIGGER IF EXISTS evaluation_configuration_immutable
    ON invst_evaluation.evaluation_run;
CREATE TRIGGER evaluation_configuration_immutable
    BEFORE UPDATE ON invst_evaluation.evaluation_run
    FOR EACH ROW EXECUTE FUNCTION invst_evaluation.protect_evaluation_configuration();

CREATE OR REPLACE FUNCTION invst_evaluation.protect_terminal_validity()
RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF OLD.status IN ('VALID', 'INVALID') THEN
        RAISE EXCEPTION 'terminal evaluation validity is immutable';
    END IF;
    RETURN NEW;
END;
$$;

DROP TRIGGER IF EXISTS evaluation_validity_terminal
    ON invst_evaluation.evaluation_validity;
CREATE TRIGGER evaluation_validity_terminal
    BEFORE UPDATE ON invst_evaluation.evaluation_validity
    FOR EACH ROW EXECUTE FUNCTION invst_evaluation.protect_terminal_validity();

CREATE OR REPLACE FUNCTION invst_evaluation.capture_case_event_source()
RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
    row_json jsonb := to_jsonb(NEW);
    source_case_id uuid;
    run_id uuid;
    canonical_state_version bigint;
    canonical_commit_id uuid;
    canonical_phase text;
    canonical_lifecycle text;
    source_ref text;
    source_status text;
    event_kind text := TG_ARGV[0];
BEGIN
    IF TG_TABLE_SCHEMA = 'invst_query' AND TG_TABLE_NAME = 'query_attempt' THEN
        SELECT qa.case_id INTO source_case_id
        FROM invst_query.query_action qa
        WHERE qa.action_id = NEW.action_id;
    ELSIF TG_TABLE_SCHEMA = 'invst_core' AND TG_TABLE_NAME = 'conclusion_attempt' THEN
        SELECT cc.case_id INTO source_case_id
        FROM invst_core.conclusion_candidate cc
        WHERE cc.conclusion_candidate_id = NEW.conclusion_candidate_id;
    ELSE
        source_case_id := NULLIF(row_json ->> 'case_id', '')::uuid;
    END IF;

    IF source_case_id IS NULL THEN
        RETURN NEW;
    END IF;

    SELECT c.evaluation_run_id, c.state_version, c.current_commit_id,
           c.sop_phase, c.lifecycle_status
    INTO run_id, canonical_state_version, canonical_commit_id,
         canonical_phase, canonical_lifecycle
    FROM invst_core.case_record c
    WHERE c.case_id = source_case_id;

    IF run_id IS NULL THEN
        RETURN NEW;
    END IF;

    source_ref := TG_TABLE_SCHEMA || '.' || TG_TABLE_NAME || ':' ||
        COALESCE(row_json ->> TG_ARGV[1], source_case_id::text);
    source_status := CASE
        WHEN array_length(TG_ARGV, 1) >= 3 THEN row_json ->> TG_ARGV[2]
        ELSE NULL
    END;

    INSERT INTO invst_evaluation.case_event_source
        (evaluation_run_id, case_id, kind, state_version, commit_id, phase,
         lifecycle_status, subject_ref, status_code, idempotency_key)
    VALUES
        (run_id, source_case_id, event_kind, canonical_state_version,
         COALESCE(NULLIF(row_json ->> 'commit_id', '')::uuid, canonical_commit_id),
         canonical_phase, canonical_lifecycle, source_ref, source_status,
         TG_TABLE_SCHEMA || '.' || TG_TABLE_NAME || ':' ||
         COALESCE(row_json ->> TG_ARGV[1], source_case_id::text) || ':' ||
         event_kind || ':' || md5(row_json::text))
    ON CONFLICT (case_id, idempotency_key) DO NOTHING;
    RETURN NEW;
END;
$$;

DROP TRIGGER IF EXISTS evaluation_case_created ON invst_core.case_record;
CREATE TRIGGER evaluation_case_created
    AFTER INSERT ON invst_core.case_record
    FOR EACH ROW EXECUTE FUNCTION invst_evaluation.capture_case_event_source(
        'CASE_CREATED', 'case_id', 'lifecycle_status'
    );

DROP TRIGGER IF EXISTS evaluation_case_waiting ON invst_core.case_record;
CREATE TRIGGER evaluation_case_waiting
    AFTER UPDATE OF lifecycle_status, waiting_reason, waiting_ref ON invst_core.case_record
    FOR EACH ROW
    WHEN (NEW.evaluation_run_id IS NOT NULL AND
          NEW.lifecycle_status IN ('WAITING_EXTERNAL', 'WAITING_HUMAN') AND
          (OLD.lifecycle_status, OLD.waiting_reason, OLD.waiting_ref) IS DISTINCT FROM
          (NEW.lifecycle_status, NEW.waiting_reason, NEW.waiting_ref))
    EXECUTE FUNCTION invst_evaluation.capture_case_event_source(
        'WAITING', 'case_id', 'waiting_reason'
    );

DROP TRIGGER IF EXISTS evaluation_case_error ON invst_core.case_record;
CREATE TRIGGER evaluation_case_error
    AFTER UPDATE OF block_scope, terminal_reason_code ON invst_core.case_record
    FOR EACH ROW
    WHEN (NEW.evaluation_run_id IS NOT NULL AND NEW.terminal_reason_code IS NOT NULL AND
          (OLD.block_scope, OLD.terminal_reason_code) IS DISTINCT FROM
          (NEW.block_scope, NEW.terminal_reason_code))
    EXECUTE FUNCTION invst_evaluation.capture_case_event_source(
        'ERROR', 'case_id', 'terminal_reason_code'
    );

DROP TRIGGER IF EXISTS evaluation_activation_event ON invst_agent.agent_activation;
CREATE TRIGGER evaluation_activation_event
    AFTER INSERT OR UPDATE OF state, output_state_version, output_phase
    ON invst_agent.agent_activation
    FOR EACH ROW EXECUTE FUNCTION invst_evaluation.capture_case_event_source(
        'ACTIVATION', 'activation_id', 'state'
    );

DROP TRIGGER IF EXISTS evaluation_sop_event ON invst_agent.sop_decision;
CREATE TRIGGER evaluation_sop_event
    AFTER INSERT OR UPDATE OF result ON invst_agent.sop_decision
    FOR EACH ROW EXECUTE FUNCTION invst_evaluation.capture_case_event_source(
        'SOP_DECISION', 'sop_decision_id', 'result'
    );

DROP TRIGGER IF EXISTS evaluation_round_event ON invst_core.round_record;
CREATE TRIGGER evaluation_round_event
    AFTER INSERT OR UPDATE OF state ON invst_core.round_record
    FOR EACH ROW EXECUTE FUNCTION invst_evaluation.capture_case_event_source(
        'ROUND', 'round_id', 'state'
    );

DROP TRIGGER IF EXISTS evaluation_query_action_event ON invst_query.query_action;
CREATE TRIGGER evaluation_query_action_event
    AFTER INSERT OR UPDATE OF state ON invst_query.query_action
    FOR EACH ROW EXECUTE FUNCTION invst_evaluation.capture_case_event_source(
        'QUERY_ACTION', 'action_id', 'state'
    );

DROP TRIGGER IF EXISTS evaluation_query_attempt_event ON invst_query.query_attempt;
CREATE TRIGGER evaluation_query_attempt_event
    AFTER INSERT OR UPDATE OF state ON invst_query.query_attempt
    FOR EACH ROW EXECUTE FUNCTION invst_evaluation.capture_case_event_source(
        'QUERY_ATTEMPT', 'attempt_id', 'state'
    );

DROP TRIGGER IF EXISTS evaluation_receipt_event ON invst_query.receipt;
CREATE TRIGGER evaluation_receipt_event
    AFTER INSERT ON invst_query.receipt
    FOR EACH ROW EXECUTE FUNCTION invst_evaluation.capture_case_event_source(
        'RECEIPT', 'receipt_id', 'validation_status'
    );

DROP TRIGGER IF EXISTS evaluation_wakeup_event ON invst_agent.wakeup_event;
CREATE TRIGGER evaluation_wakeup_event
    AFTER INSERT OR UPDATE OF state ON invst_agent.wakeup_event
    FOR EACH ROW EXECUTE FUNCTION invst_evaluation.capture_case_event_source(
        'WAKEUP', 'event_id', 'state'
    );

DROP TRIGGER IF EXISTS evaluation_review_event ON invst_core.evidence_review_batch;
CREATE TRIGGER evaluation_review_event
    AFTER INSERT OR UPDATE OF state ON invst_core.evidence_review_batch
    FOR EACH ROW EXECUTE FUNCTION invst_evaluation.capture_case_event_source(
        'EVIDENCE_REVIEW', 'review_batch_id', 'state'
    );

DROP TRIGGER IF EXISTS evaluation_commit_event ON invst_core.case_commit;
CREATE TRIGGER evaluation_commit_event
    AFTER INSERT ON invst_core.case_commit
    FOR EACH ROW EXECUTE FUNCTION invst_evaluation.capture_case_event_source(
        'TREE_GRAPH_COMMIT', 'commit_id', 'commit_seq'
    );

DROP TRIGGER IF EXISTS evaluation_conclusion_event ON invst_core.conclusion_attempt;
CREATE TRIGGER evaluation_conclusion_event
    AFTER INSERT ON invst_core.conclusion_attempt
    FOR EACH ROW EXECUTE FUNCTION invst_evaluation.capture_case_event_source(
        'CONCLUSION_ATTEMPT', 'conclusion_attempt_id', 'result'
    );

DROP TRIGGER IF EXISTS evaluation_report_event ON invst_core.case_report;
CREATE TRIGGER evaluation_report_event
    AFTER INSERT ON invst_core.case_report
    FOR EACH ROW EXECUTE FUNCTION invst_evaluation.capture_case_event_source(
        'REPORT', 'task_id', 'report_digest'
    );

COMMIT;
