CREATE TABLE IF NOT EXISTS invst_projection.projection_watermark (
    case_id uuid PRIMARY KEY REFERENCES invst_core.case_record,
    highest_contiguous_commit_seq bigint NOT NULL DEFAULT 0
        CHECK (highest_contiguous_commit_seq >= 0),
    updated_at timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS graph_projection_outbox_claim_idx
    ON invst_projection.graph_projection_outbox (state, lease_expires_at, created_at)
    WHERE state IN ('PENDING', 'LEASED');
