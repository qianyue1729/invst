"""Deterministic QueryWorker budget adapter."""

from collections.abc import Mapping
from typing import Any
from uuid import UUID

from invst.domain.query import BudgetAccount, BudgetResource
from invst.workers.query.budget import (
    ESTIMATE_KEY_BY_RESOURCE,
    QueryBudgetReservation,
)


class InMemoryQueryBudgetController:
    def __init__(self, *, case_limits: Mapping[BudgetResource, int]) -> None:
        missing = set(ESTIMATE_KEY_BY_RESOURCE) - case_limits.keys()
        if missing:
            raise ValueError(f"query budget limits are incomplete: {sorted(missing)}")
        self._limits = dict(case_limits)
        self._accounts: dict[tuple[UUID, BudgetResource], BudgetAccount] = {}

    def reserve(self, action: Mapping[str, Any]) -> tuple[QueryBudgetReservation, ...]:
        case_id = UUID(str(action["case_id"]))
        attempt_id = UUID(str(action["attempt_id"]))
        estimated = action["query_plan_json"]["estimated_usage"]
        reservations: list[QueryBudgetReservation] = []
        try:
            for resource, key in ESTIMATE_KEY_BY_RESOURCE.items():
                amount = int(estimated[key])
                if amount <= 0:
                    continue
                account = self._accounts.setdefault(
                    (case_id, resource), BudgetAccount(resource, self._limits[resource])
                )
                effect_key = f"query-attempt:{attempt_id}:{resource.value}:reserve"
                account.reserve(effect_key, amount)
                reservations.append(QueryBudgetReservation(resource, effect_key, amount))
        except Exception:
            for reservation in reservations:
                self._accounts[(case_id, reservation.resource)].settle(
                    str(reservation.reservation_ref),
                    0,
                    f"query-attempt:{attempt_id}:{reservation.resource.value}:reserve-aborted",
                )
            raise
        return tuple(reservations)

    def settle(
        self,
        action: Mapping[str, Any],
        reservations: tuple[QueryBudgetReservation, ...],
        actual_usage: Mapping[str, int],
    ) -> None:
        case_id = UUID(str(action["case_id"]))
        attempt_id = UUID(str(action["attempt_id"]))
        for reservation in reservations:
            key = ESTIMATE_KEY_BY_RESOURCE[reservation.resource]
            self._accounts[(case_id, reservation.resource)].settle(
                str(reservation.reservation_ref),
                int(actual_usage[key]),
                f"query-attempt:{attempt_id}:{reservation.resource.value}:settle",
            )

    def consumed(self, case_id: UUID, resource: BudgetResource) -> int:
        account = self._accounts.get((case_id, resource))
        return account.consumed if account is not None else 0
