# pyright: reportArgumentType=false
# pyright: reportReturnType=false
"""Transactional PostgreSQL budget reservation and settlement ledger."""

from dataclasses import dataclass
from uuid import UUID

import psycopg
from psycopg.rows import dict_row

from invst.application.ids import new_uuid7
from invst.domain.query import BudgetExceeded, BudgetResource


@dataclass(frozen=True, slots=True)
class BudgetSnapshot:
    limit: int
    reserved: int
    consumed: int


class PostgresBudgetLedger:
    def __init__(self, dsn: str) -> None:
        self._dsn = dsn

    def _connect(self) -> psycopg.Connection[dict[str, object]]:
        return psycopg.connect(self._dsn, row_factory=dict_row)

    def create_account(
        self,
        *,
        scope_type: str,
        scope_ref: UUID,
        resource: BudgetResource,
        limit: int,
    ) -> UUID:
        if limit <= 0:
            raise ValueError("budget limit must be positive")
        account_id = new_uuid7()
        with self._connect() as connection, connection.cursor() as cursor:
            cursor.execute(
                """
                INSERT INTO invst_query.budget_account
                    (account_id, scope_type, scope_ref, resource, limit_amount)
                VALUES (%s, %s, %s, %s, %s)
                ON CONFLICT (scope_type, scope_ref, resource) DO UPDATE
                SET scope_ref = EXCLUDED.scope_ref
                RETURNING account_id, limit_amount
                """,
                (account_id, scope_type, scope_ref, resource.value, limit),
            )
            row = cursor.fetchone()
            if row is None:
                raise RuntimeError("budget account creation returned no row")
            if int(row["limit_amount"]) != limit:
                raise ValueError("existing budget account has a different finite limit")
            return UUID(str(row["account_id"]))

    def reserve(self, account_id: UUID, effect_key: str, amount: int) -> UUID:
        if amount <= 0:
            raise ValueError("reservation must be positive")
        reservation_id = new_uuid7()
        with self._connect() as connection, connection.cursor() as cursor:
            account = self._lock_account(cursor, account_id)
            cursor.execute(
                """
                SELECT reservation_id, amount FROM invst_query.budget_reservation
                WHERE effect_key = %s
                """,
                (effect_key,),
            )
            existing = cursor.fetchone()
            if existing is not None:
                if int(existing["amount"]) != amount:
                    raise ValueError("idempotency key reused with different reservation")
                return UUID(str(existing["reservation_id"]))
            reserved_after = int(account["reserved_amount"]) + amount
            consumed = int(account["consumed_amount"])
            if reserved_after + consumed > int(account["limit_amount"]):
                raise BudgetExceeded(str(account["resource"]))
            cursor.execute(
                """
                INSERT INTO invst_query.budget_reservation
                    (reservation_id, account_id, effect_key, amount, state)
                VALUES (%s, %s, %s, %s, 'ACTIVE')
                """,
                (reservation_id, account_id, effect_key, amount),
            )
            cursor.execute(
                """
                UPDATE invst_query.budget_account SET reserved_amount = %s
                WHERE account_id = %s
                """,
                (reserved_after, account_id),
            )
            self._insert_ledger(
                cursor,
                account_id=account_id,
                reservation_id=reservation_id,
                effect_key=effect_key,
                kind="RESERVE",
                amount=amount,
                reserved_after=reserved_after,
                consumed_after=consumed,
            )
            return reservation_id

    def settle(
        self,
        *,
        reservation_id: UUID,
        actual: int,
        effect_key: str,
    ) -> None:
        if actual < 0:
            raise ValueError("actual usage cannot be negative")
        with self._connect() as connection, connection.cursor() as cursor:
            cursor.execute(
                """
                SELECT * FROM invst_query.budget_reservation
                WHERE reservation_id = %s FOR UPDATE
                """,
                (reservation_id,),
            )
            reservation = cursor.fetchone()
            if reservation is None:
                raise ValueError("unknown reservation")
            if reservation["state"] == "SETTLED":
                if (
                    reservation["settlement_effect_key"] != effect_key
                    or int(reservation["actual_amount"]) != actual
                ):
                    raise ValueError("reservation already settled by another effect")
                return
            account_id = UUID(str(reservation["account_id"]))
            account = self._lock_account(cursor, account_id)
            reserved_after = int(account["reserved_amount"]) - int(reservation["amount"])
            consumed_after = int(account["consumed_amount"]) + actual
            if reserved_after + consumed_after > int(account["limit_amount"]):
                raise BudgetExceeded(str(account["resource"]))
            cursor.execute(
                """
                UPDATE invst_query.budget_account
                SET reserved_amount = %s, consumed_amount = %s WHERE account_id = %s
                """,
                (reserved_after, consumed_after, account_id),
            )
            cursor.execute(
                """
                UPDATE invst_query.budget_reservation
                SET state = 'SETTLED', settlement_effect_key = %s,
                    actual_amount = %s, settled_at = now()
                WHERE reservation_id = %s
                """,
                (effect_key, actual, reservation_id),
            )
            self._insert_ledger(
                cursor,
                account_id=account_id,
                reservation_id=reservation_id,
                effect_key=effect_key,
                kind="CONSUME",
                amount=actual,
                reserved_after=reserved_after,
                consumed_after=consumed_after,
            )
            released = int(reservation["amount"]) - actual
            if released > 0:
                self._insert_ledger(
                    cursor,
                    account_id=account_id,
                    reservation_id=reservation_id,
                    effect_key=f"{effect_key}:release",
                    kind="RELEASE",
                    amount=released,
                    reserved_after=reserved_after,
                    consumed_after=consumed_after,
                )

    def snapshot(self, account_id: UUID) -> BudgetSnapshot:
        with self._connect() as connection, connection.cursor() as cursor:
            cursor.execute(
                """
                SELECT limit_amount, reserved_amount, consumed_amount
                FROM invst_query.budget_account WHERE account_id = %s
                """,
                (account_id,),
            )
            row = cursor.fetchone()
            if row is None:
                raise ValueError("unknown budget account")
            return BudgetSnapshot(
                int(row["limit_amount"]),
                int(row["reserved_amount"]),
                int(row["consumed_amount"]),
            )

    @staticmethod
    def _lock_account(
        cursor: psycopg.Cursor[dict[str, object]], account_id: UUID
    ) -> dict[str, object]:
        cursor.execute(
            "SELECT * FROM invst_query.budget_account WHERE account_id = %s FOR UPDATE",
            (account_id,),
        )
        row = cursor.fetchone()
        if row is None:
            raise ValueError("unknown budget account")
        return row

    @staticmethod
    def _insert_ledger(
        cursor: psycopg.Cursor[dict[str, object]],
        *,
        account_id: UUID,
        reservation_id: UUID,
        effect_key: str,
        kind: str,
        amount: int,
        reserved_after: int,
        consumed_after: int,
    ) -> None:
        cursor.execute(
            """
            INSERT INTO invst_query.budget_ledger_entry
                (ledger_entry_id, account_id, reservation_id, effect_key, kind,
                 amount, reserved_after, consumed_after)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
            """,
            (
                new_uuid7(),
                account_id,
                reservation_id,
                effect_key,
                kind,
                amount,
                reserved_after,
                consumed_after,
            ),
        )
