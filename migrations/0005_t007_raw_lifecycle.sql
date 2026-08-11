ALTER TABLE invst_query.raw_object_metadata
    ADD COLUMN IF NOT EXISTS compression text NOT NULL DEFAULT 'NONE',
    ADD COLUMN IF NOT EXISTS nonce_metadata text,
    ADD COLUMN IF NOT EXISTS retention_until timestamptz;

ALTER TABLE invst_query.raw_object_metadata
    ALTER COLUMN wrapped_dek DROP NOT NULL;

CREATE UNIQUE INDEX IF NOT EXISTS raw_object_internal_locator_unique
    ON invst_query.raw_object_metadata (internal_object_locator);

CREATE TABLE IF NOT EXISTS invst_query.raw_ingest_journal (
    journal_id uuid PRIMARY KEY,
    attempt_id uuid NOT NULL UNIQUE REFERENCES invst_query.query_attempt,
    deployment_id uuid NOT NULL REFERENCES invst_core.deployment,
    case_id uuid NOT NULL REFERENCES invst_core.case_record,
    object_key_digest char(64) NOT NULL CHECK (object_key_digest ~ '^[0-9a-f]{64}$'),
    internal_recovery_json jsonb NOT NULL,
    state text NOT NULL CHECK (
        state IN ('PLANNED', 'OBJECT_STORED', 'RECEIPT_LINKED', 'CLEANUP_PENDING')
    ),
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS invst_audit.raw_evidence_access (
    access_id uuid PRIMARY KEY,
    deployment_id uuid NOT NULL REFERENCES invst_core.deployment,
    case_id uuid NOT NULL REFERENCES invst_core.case_record,
    receipt_id uuid NOT NULL REFERENCES invst_query.receipt,
    actor_id text NOT NULL,
    purpose text NOT NULL,
    selector_digest char(64) NOT NULL CHECK (selector_digest ~ '^[0-9a-f]{64}$'),
    field_path_digest char(64) NOT NULL CHECK (field_path_digest ~ '^[0-9a-f]{64}$'),
    result text NOT NULL CHECK (result IN ('ALLOWED', 'DENIED', 'BLOCKED')),
    created_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS invst_governance.retention_hold (
    hold_id uuid PRIMARY KEY,
    deployment_id uuid NOT NULL REFERENCES invst_core.deployment,
    raw_object_id uuid NOT NULL REFERENCES invst_query.raw_object_metadata,
    actor_id text NOT NULL,
    reason text NOT NULL,
    expires_at timestamptz,
    released_at timestamptz,
    effect_key text NOT NULL UNIQUE,
    created_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS invst_query.raw_object_tombstone (
    tombstone_id uuid PRIMARY KEY,
    raw_object_id uuid NOT NULL UNIQUE,
    deployment_id uuid NOT NULL REFERENCES invst_core.deployment,
    case_id uuid NOT NULL REFERENCES invst_core.case_record,
    ciphertext_sha256 char(64) NOT NULL CHECK (ciphertext_sha256 ~ '^[0-9a-f]{64}$'),
    plaintext_sha256 char(64) NOT NULL CHECK (plaintext_sha256 ~ '^[0-9a-f]{64}$'),
    deleted_at timestamptz NOT NULL,
    reason text NOT NULL
);

CREATE OR REPLACE FUNCTION invst_query.reject_raw_tombstone_mutation()
RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION 'raw tombstones are immutable';
END;
$$;

DROP TRIGGER IF EXISTS raw_tombstone_immutable ON invst_query.raw_object_tombstone;
CREATE TRIGGER raw_tombstone_immutable
BEFORE UPDATE OR DELETE ON invst_query.raw_object_tombstone
FOR EACH ROW EXECUTE FUNCTION invst_query.reject_raw_tombstone_mutation();
