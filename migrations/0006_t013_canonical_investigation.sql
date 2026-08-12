BEGIN;

CREATE TABLE IF NOT EXISTS invst_agent.model_invocation_audit (
    invocation_id uuid PRIMARY KEY,
    case_id uuid NOT NULL REFERENCES invst_core.case_record,
    activation_id uuid NOT NULL REFERENCES invst_agent.agent_activation,
    phase text NOT NULL,
    state_version bigint NOT NULL CHECK (state_version >= 0),
    model_provider text NOT NULL,
    model_id text NOT NULL,
    prompt_bundle_version text NOT NULL,
    prompt_digest char(64) NOT NULL CHECK (prompt_digest ~ '^[0-9a-f]{64}$'),
    input_digest char(64) NOT NULL CHECK (input_digest ~ '^[0-9a-f]{64}$'),
    output_digest char(64) NOT NULL CHECK (output_digest ~ '^[0-9a-f]{64}$'),
    input_tokens bigint NOT NULL CHECK (input_tokens >= 0),
    output_tokens bigint NOT NULL CHECK (output_tokens >= 0),
    latency_ms bigint NOT NULL CHECK (latency_ms >= 0),
    created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS model_invocation_case_activation
    ON invst_agent.model_invocation_audit (case_id, activation_id, created_at);

CREATE TABLE IF NOT EXISTS invst_query.investigation_intent (
    intent_id uuid PRIMARY KEY,
    case_id uuid NOT NULL REFERENCES invst_core.case_record,
    round_id uuid NOT NULL REFERENCES invst_core.round_record,
    client_ref text NOT NULL,
    gap_ref uuid NOT NULL,
    parent_intent_id uuid REFERENCES invst_query.investigation_intent,
    refinement_index integer NOT NULL DEFAULT 0 CHECK (refinement_index >= 0),
    model_invocation_id uuid REFERENCES invst_agent.model_invocation_audit,
    intent_json jsonb NOT NULL,
    intent_digest char(64) NOT NULL CHECK (intent_digest ~ '^[0-9a-f]{64}$'),
    status text NOT NULL CHECK (
        status IN ('PROPOSED', 'COMPILED', 'REFINE_REQUIRED', 'UNCOMPILABLE', 'BUDGET_EXHAUSTED')
    ),
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (case_id, round_id, client_ref, model_invocation_id)
);

CREATE TABLE IF NOT EXISTS invst_query.intent_compile_record (
    compile_id uuid PRIMARY KEY,
    intent_id uuid NOT NULL REFERENCES invst_query.investigation_intent,
    attempt_index integer NOT NULL CHECK (attempt_index > 0),
    asset_version_or_candidate_digest text NOT NULL,
    capability_snapshot_id uuid NOT NULL REFERENCES invst_asset.capability_snapshot,
    budget_view_digest char(64) NOT NULL CHECK (budget_view_digest ~ '^[0-9a-f]{64}$'),
    result_kind text NOT NULL CHECK (result_kind IN ('COMPILED', 'REFINE')),
    query_plan_json jsonb,
    feedback_json jsonb,
    result_digest char(64) NOT NULL CHECK (result_digest ~ '^[0-9a-f]{64}$'),
    effect_key text NOT NULL UNIQUE,
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (intent_id, attempt_index),
    CHECK ((query_plan_json IS NOT NULL) <> (feedback_json IS NOT NULL))
);

ALTER TABLE invst_query.query_action
    ADD COLUMN IF NOT EXISTS intent_id uuid REFERENCES invst_query.investigation_intent;
ALTER TABLE invst_query.query_action
    ADD COLUMN IF NOT EXISTS compile_id uuid REFERENCES invst_query.intent_compile_record;
ALTER TABLE invst_query.query_action
    ADD COLUMN IF NOT EXISTS budget_reservation_refs_json jsonb NOT NULL DEFAULT '[]'::jsonb;

CREATE TABLE IF NOT EXISTS invst_core.evidence_review_batch (
    review_batch_id uuid PRIMARY KEY,
    case_id uuid NOT NULL REFERENCES invst_core.case_record,
    round_id uuid NOT NULL REFERENCES invst_core.round_record,
    receipt_set_json jsonb NOT NULL,
    receipt_set_digest char(64) NOT NULL CHECK (receipt_set_digest ~ '^[0-9a-f]{64}$'),
    input_commit_id uuid NOT NULL REFERENCES invst_core.case_commit,
    activation_id uuid NOT NULL REFERENCES invst_agent.agent_activation,
    model_invocation_id uuid REFERENCES invst_agent.model_invocation_audit,
    state text NOT NULL CHECK (state IN ('READY', 'IN_REVIEW', 'SUBMITTED', 'COMMITTED', 'FAILED')),
    output_json jsonb NOT NULL,
    output_digest char(64) NOT NULL CHECK (output_digest ~ '^[0-9a-f]{64}$'),
    output_commit_id uuid REFERENCES invst_core.case_commit DEFERRABLE INITIALLY DEFERRED,
    error_scope text,
    error_code text,
    created_at timestamptz NOT NULL DEFAULT now(),
    committed_at timestamptz,
    UNIQUE (round_id, receipt_set_digest)
);

CREATE TABLE IF NOT EXISTS invst_core.hypothesis (
    hypothesis_id uuid PRIMARY KEY,
    case_id uuid NOT NULL REFERENCES invst_core.case_record,
    review_batch_id uuid NOT NULL REFERENCES invst_core.evidence_review_batch,
    first_commit_id uuid NOT NULL REFERENCES invst_core.case_commit DEFERRABLE INITIALLY DEFERRED,
    inference_type text NOT NULL,
    statement text NOT NULL,
    suggested_gap text NOT NULL,
    confidence text NOT NULL,
    supporting_bindings_json jsonb NOT NULL,
    hypothesis_digest char(64) NOT NULL CHECK (hypothesis_digest ~ '^[0-9a-f]{64}$'),
    created_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS invst_core.conclusion_candidate (
    conclusion_candidate_id uuid PRIMARY KEY,
    case_id uuid NOT NULL REFERENCES invst_core.case_record,
    commit_id uuid NOT NULL REFERENCES invst_core.case_commit,
    activation_id uuid NOT NULL REFERENCES invst_agent.agent_activation,
    model_invocation_id uuid REFERENCES invst_agent.model_invocation_audit,
    strategy_version_ref text NOT NULL,
    repair_index integer NOT NULL DEFAULT 0 CHECK (repair_index >= 0),
    candidate_json jsonb NOT NULL,
    candidate_digest char(64) NOT NULL CHECK (candidate_digest ~ '^[0-9a-f]{64}$'),
    state text NOT NULL CHECK (
        state IN ('SUBMITTED', 'VERIFIED', 'REPAIRABLE', 'REPLAN', 'TERMINAL')
    ),
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (case_id, commit_id, repair_index)
);

CREATE TABLE IF NOT EXISTS invst_core.conclusion_attempt (
    conclusion_attempt_id uuid PRIMARY KEY,
    conclusion_candidate_id uuid NOT NULL REFERENCES invst_core.conclusion_candidate,
    attempt_index integer NOT NULL CHECK (attempt_index > 0),
    verifier_version text NOT NULL,
    result text NOT NULL CHECK (result IN ('VALID', 'REPAIRABLE', 'REPLAN', 'TERMINAL')),
    failure_codes jsonb NOT NULL,
    result_digest char(64) NOT NULL CHECK (result_digest ~ '^[0-9a-f]{64}$'),
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (conclusion_candidate_id, attempt_index)
);

ALTER TABLE invst_core.conclusion_proof
    ADD COLUMN IF NOT EXISTS conclusion_candidate_id uuid
        REFERENCES invst_core.conclusion_candidate;

ALTER TABLE invst_query.budget_account
    DROP CONSTRAINT IF EXISTS budget_account_scope_type_check;
ALTER TABLE invst_query.budget_account
    ADD CONSTRAINT budget_account_scope_type_check CHECK (
        scope_type IN ('DEPLOYMENT', 'CASE', 'ROUND', 'ACTION', 'ATTEMPT', 'ACTIVATION')
    );

COMMIT;
