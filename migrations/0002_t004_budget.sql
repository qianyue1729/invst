CREATE TABLE IF NOT EXISTS invst_query.budget_account (
    account_id uuid PRIMARY KEY,
    scope_type text NOT NULL CHECK (scope_type IN ('DEPLOYMENT', 'CASE', 'ROUND', 'ACTION', 'ACTIVATION')),
    scope_ref uuid NOT NULL,
    resource text NOT NULL CHECK (resource IN ('CALLS', 'ROWS', 'BYTES', 'COST_UNITS', 'TOKENS', 'WALL_TIME_MS', 'ACTIONS')),
    limit_amount bigint NOT NULL CHECK (limit_amount > 0),
    reserved_amount bigint NOT NULL DEFAULT 0 CHECK (reserved_amount >= 0),
    consumed_amount bigint NOT NULL DEFAULT 0 CHECK (consumed_amount >= 0),
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (scope_type, scope_ref, resource),
    CHECK (reserved_amount + consumed_amount <= limit_amount)
);

CREATE TABLE IF NOT EXISTS invst_query.budget_reservation (
    reservation_id uuid PRIMARY KEY,
    account_id uuid NOT NULL REFERENCES invst_query.budget_account,
    effect_key text NOT NULL UNIQUE,
    amount bigint NOT NULL CHECK (amount > 0),
    state text NOT NULL CHECK (state IN ('ACTIVE', 'SETTLED')),
    settlement_effect_key text UNIQUE,
    actual_amount bigint CHECK (actual_amount >= 0),
    created_at timestamptz NOT NULL DEFAULT now(),
    settled_at timestamptz
);
CREATE INDEX IF NOT EXISTS budget_reservation_active_idx
    ON invst_query.budget_reservation (account_id, state)
    WHERE state = 'ACTIVE';

CREATE TABLE IF NOT EXISTS invst_query.budget_ledger_entry (
    ledger_entry_id uuid PRIMARY KEY,
    account_id uuid NOT NULL REFERENCES invst_query.budget_account,
    reservation_id uuid NOT NULL REFERENCES invst_query.budget_reservation,
    effect_key text NOT NULL UNIQUE,
    kind text NOT NULL CHECK (kind IN ('RESERVE', 'CONSUME', 'RELEASE')),
    amount bigint NOT NULL CHECK (amount >= 0),
    reserved_after bigint NOT NULL CHECK (reserved_after >= 0),
    consumed_after bigint NOT NULL CHECK (consumed_after >= 0),
    created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS budget_ledger_account_order_idx
    ON invst_query.budget_ledger_entry (account_id, created_at, ledger_entry_id);

CREATE OR REPLACE FUNCTION invst_query.reject_budget_ledger_mutation()
RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION 'budget ledger is append-only';
END;
$$;

DROP TRIGGER IF EXISTS budget_ledger_no_update_delete
    ON invst_query.budget_ledger_entry;
CREATE TRIGGER budget_ledger_no_update_delete
BEFORE UPDATE OR DELETE ON invst_query.budget_ledger_entry
FOR EACH ROW EXECUTE FUNCTION invst_query.reject_budget_ledger_mutation();
