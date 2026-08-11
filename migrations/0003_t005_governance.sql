CREATE SCHEMA IF NOT EXISTS invst_governance;

CREATE TABLE IF NOT EXISTS invst_asset.capability_tool_schema (
    capability_snapshot_id uuid NOT NULL REFERENCES invst_asset.capability_snapshot,
    capability_ref text NOT NULL,
    canonical_schema_json jsonb NOT NULL,
    description text NOT NULL,
    read_only_declaration boolean NOT NULL,
    schema_fingerprint char(64) NOT NULL CHECK (schema_fingerprint ~ '^[0-9a-f]{64}$'),
    PRIMARY KEY (capability_snapshot_id, capability_ref)
);

CREATE TABLE IF NOT EXISTS invst_asset.candidate_working_copy (
    candidate_id uuid PRIMARY KEY,
    deployment_id uuid NOT NULL REFERENCES invst_core.deployment,
    data_source_instance_id uuid NOT NULL REFERENCES invst_asset.data_source_instance,
    capability_snapshot_id uuid NOT NULL REFERENCES invst_asset.capability_snapshot,
    adapter_json jsonb NOT NULL,
    strategy_json jsonb NOT NULL,
    combination_json jsonb NOT NULL,
    content_digest char(64) NOT NULL CHECK (content_digest ~ '^[0-9a-f]{64}$'),
    updated_at timestamptz NOT NULL,
    updated_by_invocation_id uuid NOT NULL,
    status text NOT NULL CHECK (status IN ('ACTIVE', 'PROMOTED', 'DISCARDED'))
);
CREATE UNIQUE INDEX IF NOT EXISTS candidate_one_active_per_source
    ON invst_asset.candidate_working_copy (deployment_id, data_source_instance_id)
    WHERE status = 'ACTIVE';

ALTER TABLE invst_query.receipt
    ADD COLUMN IF NOT EXISTS asset_source_mode text
        CHECK (asset_source_mode IN ('APPROVED', 'CANDIDATE')),
    ADD COLUMN IF NOT EXISTS asset_version_or_candidate_digest text;

UPDATE invst_query.receipt r
SET asset_source_mode = c.asset_mode,
    asset_version_or_candidate_digest = CASE
        WHEN c.asset_mode = 'APPROVED' THEN av.version
        ELSE cw.content_digest
    END
FROM invst_core.case_record c
LEFT JOIN invst_asset.approved_asset_bundle_version av
  ON av.asset_bundle_version_id = c.asset_bundle_version_id
LEFT JOIN invst_asset.candidate_working_copy cw
  ON cw.candidate_id = c.candidate_id
WHERE r.case_id = c.case_id
  AND (r.asset_source_mode IS NULL OR r.asset_version_or_candidate_digest IS NULL);

ALTER TABLE invst_query.receipt
    ALTER COLUMN asset_source_mode SET NOT NULL,
    ALTER COLUMN asset_version_or_candidate_digest SET NOT NULL;

CREATE TABLE IF NOT EXISTS invst_audit.candidate_digest_change (
    change_id uuid PRIMARY KEY,
    candidate_id uuid NOT NULL REFERENCES invst_asset.candidate_working_copy,
    old_digest char(64) CHECK (old_digest ~ '^[0-9a-f]{64}$'),
    new_digest char(64) NOT NULL CHECK (new_digest ~ '^[0-9a-f]{64}$'),
    invocation_id uuid NOT NULL,
    changed_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS invst_governance.review_session (
    review_session_id uuid PRIMARY KEY,
    case_id uuid NOT NULL REFERENCES invst_core.case_record,
    proof_id uuid NOT NULL REFERENCES invst_core.conclusion_proof,
    candidate_id uuid NOT NULL REFERENCES invst_asset.candidate_working_copy,
    candidate_digest char(64) NOT NULL CHECK (candidate_digest ~ '^[0-9a-f]{64}$'),
    display_refs_json jsonb NOT NULL,
    review_digest char(64) NOT NULL CHECK (review_digest ~ '^[0-9a-f]{64}$'),
    effect_key text NOT NULL UNIQUE,
    status text NOT NULL CHECK (status IN ('OPEN', 'SUBMITTED', 'STALE', 'CANCELLED')),
    created_at timestamptz NOT NULL DEFAULT now(),
    submitted_at timestamptz
);

CREATE TABLE IF NOT EXISTS invst_governance.case_escalation_decision (
    decision_id uuid PRIMARY KEY,
    review_session_id uuid NOT NULL REFERENCES invst_governance.review_session,
    case_id uuid NOT NULL REFERENCES invst_core.case_record,
    proof_id uuid NOT NULL REFERENCES invst_core.conclusion_proof,
    review_digest char(64) NOT NULL CHECK (review_digest ~ '^[0-9a-f]{64}$'),
    decision text NOT NULL CHECK (decision IN ('APPROVE', 'REJECT', 'RETURN_FOR_EDIT')),
    actor_id text NOT NULL,
    reason text NOT NULL,
    effect_key text NOT NULL UNIQUE,
    created_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS invst_governance.asset_promotion_decision (
    decision_id uuid PRIMARY KEY,
    review_session_id uuid NOT NULL REFERENCES invst_governance.review_session,
    candidate_id uuid NOT NULL REFERENCES invst_asset.candidate_working_copy,
    candidate_digest char(64) NOT NULL CHECK (candidate_digest ~ '^[0-9a-f]{64}$'),
    capability_snapshot_id uuid NOT NULL REFERENCES invst_asset.capability_snapshot,
    decision text NOT NULL CHECK (decision IN ('APPROVE', 'REJECT', 'RETURN_FOR_EDIT')),
    actor_id text NOT NULL,
    reason text NOT NULL,
    effect_key text NOT NULL UNIQUE,
    created_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS invst_governance.asset_revocation (
    revocation_id uuid PRIMARY KEY,
    asset_bundle_version_id uuid NOT NULL REFERENCES invst_asset.approved_asset_bundle_version,
    actor_id text NOT NULL,
    reason text NOT NULL,
    effective_at timestamptz NOT NULL,
    effect_key text NOT NULL UNIQUE
);

CREATE OR REPLACE FUNCTION invst_asset.protect_approved_asset_content()
RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF ROW(NEW.source_candidate_id, NEW.approved_candidate_digest, NEW.adapter_json,
           NEW.strategy_json, NEW.combination_json, NEW.capability_compatibility_json,
           NEW.version, NEW.strategy_version_ref, NEW.approved_by_decision_id,
           NEW.approved_at)
       IS DISTINCT FROM
       ROW(OLD.source_candidate_id, OLD.approved_candidate_digest, OLD.adapter_json,
           OLD.strategy_json, OLD.combination_json, OLD.capability_compatibility_json,
           OLD.version, OLD.strategy_version_ref, OLD.approved_by_decision_id,
           OLD.approved_at) THEN
        RAISE EXCEPTION 'approved asset content is immutable';
    END IF;
    RETURN NEW;
END;
$$;

DROP TRIGGER IF EXISTS approved_asset_content_immutable
    ON invst_asset.approved_asset_bundle_version;
CREATE TRIGGER approved_asset_content_immutable
BEFORE UPDATE ON invst_asset.approved_asset_bundle_version
FOR EACH ROW EXECUTE FUNCTION invst_asset.protect_approved_asset_content();

CREATE OR REPLACE FUNCTION invst_governance.reject_decision_mutation()
RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION 'governance decisions are immutable';
END;
$$;

DROP TRIGGER IF EXISTS case_decision_immutable
    ON invst_governance.case_escalation_decision;
CREATE TRIGGER case_decision_immutable
BEFORE UPDATE OR DELETE ON invst_governance.case_escalation_decision
FOR EACH ROW EXECUTE FUNCTION invst_governance.reject_decision_mutation();

DROP TRIGGER IF EXISTS asset_decision_immutable
    ON invst_governance.asset_promotion_decision;
CREATE TRIGGER asset_decision_immutable
BEFORE UPDATE OR DELETE ON invst_governance.asset_promotion_decision
FOR EACH ROW EXECUTE FUNCTION invst_governance.reject_decision_mutation();
