"""PostgreSQL adapter for QueryWorker budget reservations."""

from collections.abc import Mapping
from typing import Any
from uuid import UUID

from invst.adapters.postgres.budget import PostgresBudgetLedger
from invst.domain.query import BudgetResource
from invst.workers.query.budget import (
    ESTIMATE_KEY_BY_RESOURCE,
    QueryBudgetReservation,
)


class PostgresQueryBudgetController:
    def __init__(
        self,
        ledger: PostgresBudgetLedger,
        *,
        case_limits: Mapping[BudgetResource, int],
    ) -> None:
        missing = set(ESTIMATE_KEY_BY_RESOURCE) - case_limits.keys()
        if missing:
            raise ValueError(f"query budget limits are incomplete: {sorted(missing)}")
        self._ledger = ledger
        self._limits = dict(case_limits)

    def reserve(self, action: Mapping[str, Any]) -> tuple[QueryBudgetReservation, ...]:
        existing_refs = action.get("budget_reservation_refs_json") or []
        if existing_refs:
            return tuple(
                QueryBudgetReservation(
                    BudgetResource(str(item["resource"])),
                    UUID(str(item["reservation_id"])),
                    int(item["amount"]),
                )
                for item in existing_refs
            )
        case_id = UUID(str(action["case_id"]))
        attempt_id = UUID(str(action["attempt_id"]))
        estimated = action["query_plan_json"]["estimated_usage"]
        reservations: list[QueryBudgetReservation] = []
        try:
            for resource, key in ESTIMATE_KEY_BY_RESOURCE.items():
                amount = int(estimated[key])
                if amount <= 0:
                    continue
                account_id = self._ledger.create_account(
                    scope_type="CASE",
                    scope_ref=case_id,
                    resource=resource,
                    limit=self._limits[resource],
                )
                ref = self._ledger.reserve(
                    account_id,
                    f"query-attempt:{attempt_id}:{resource.value}:reserve",
                    amount,
                )
                reservations.append(QueryBudgetReservation(resource, ref, amount))
        except Exception:
            self._release_partial(attempt_id, reservations)
            raise
        return tuple(reservations)

    def settle(
        self,
        action: Mapping[str, Any],
        reservations: tuple[QueryBudgetReservation, ...],
        actual_usage: Mapping[str, int],
    ) -> None:
        attempt_id = UUID(str(action["attempt_id"]))
        for reservation in reservations:
            key = ESTIMATE_KEY_BY_RESOURCE[reservation.resource]
            self._ledger.settle(
                reservation_id=UUID(str(reservation.reservation_ref)),
                actual=int(actual_usage[key]),
                effect_key=(
                    f"query-attempt:{attempt_id}:{reservation.resource.value}:"
                    f"{reservation.reservation_ref}:settle"
                ),
            )

    def _release_partial(
        self, attempt_id: UUID, reservations: list[QueryBudgetReservation]
    ) -> None:
        for reservation in reservations:
            self._ledger.settle(
                reservation_id=UUID(str(reservation.reservation_ref)),
                actual=0,
                effect_key=(
                    f"query-attempt:{attempt_id}:{reservation.resource.value}:"
                    f"{reservation.reservation_ref}:reserve-aborted"
                ),
            )
