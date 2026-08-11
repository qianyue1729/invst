"""Finite budget invariants and idempotent immutable effects."""

import pytest

from invst.adapters.postgres import PostgresBudgetLedger, apply_migrations
from invst.application.ids import new_uuid7
from invst.domain.query import BudgetAccount, BudgetExceeded, BudgetResource


def test_reserve_settle_release_and_recompute() -> None:
    account = BudgetAccount(BudgetResource.ROWS, 100)
    account.reserve("reserve:1", 60)
    account.reserve("reserve:1", 60)
    account.settle("reserve:1", 40, "settle:1")
    account.settle("reserve:1", 40, "settle:1")

    assert (account.reserved, account.consumed) == (0, 40)
    assert account.recompute() == (0, 40)
    assert [entry.kind for entry in account.ledger] == ["RESERVE", "CONSUME", "RELEASE"]


def test_budget_never_overcommits() -> None:
    account = BudgetAccount(BudgetResource.COST_UNITS, 10)
    account.reserve("reserve:1", 8)
    with pytest.raises(BudgetExceeded):
        account.reserve("reserve:2", 3)
    with pytest.raises(BudgetExceeded):
        account.settle("reserve:1", 11, "settle:1")

    assert (account.reserved, account.consumed) == (8, 0)
    assert account.recompute() == (8, 0)


def test_idempotency_keys_cannot_change_meaning() -> None:
    account = BudgetAccount(BudgetResource.CALLS, 10)
    account.reserve("reserve:1", 2)
    with pytest.raises(ValueError, match="different reservation"):
        account.reserve("reserve:1", 3)
    account.settle("reserve:1", 2, "settle:1")
    with pytest.raises(ValueError, match="different settlement"):
        account.settle("reserve:1", 1, "settle:1")


def test_postgres_ledger_is_transactional_when_configured() -> None:
    import os

    dsn = os.getenv("INVST_TEST_POSTGRES_DSN")
    if not dsn:
        pytest.skip("INVST_TEST_POSTGRES_DSN is not configured")
    apply_migrations(dsn)
    ledger = PostgresBudgetLedger(dsn)
    account_id = ledger.create_account(
        scope_type="CASE",
        scope_ref=new_uuid7(),
        resource=BudgetResource.ROWS,
        limit=100,
    )
    reservation_id = ledger.reserve(account_id, f"reserve:{account_id}", 60)
    assert ledger.reserve(account_id, f"reserve:{account_id}", 60) == reservation_id
    ledger.settle(reservation_id=reservation_id, actual=40, effect_key=f"settle:{account_id}")
    ledger.settle(reservation_id=reservation_id, actual=40, effect_key=f"settle:{account_id}")

    assert ledger.snapshot(account_id).reserved == 0
    assert ledger.snapshot(account_id).consumed == 40
