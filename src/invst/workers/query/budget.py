"""QueryWorker budget reservation/settlement port."""

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Protocol
from uuid import UUID

from invst.domain.query import BudgetResource

ESTIMATE_KEY_BY_RESOURCE = {
    BudgetResource.CALLS: "calls",
    BudgetResource.ROWS: "rows",
    BudgetResource.BYTES: "bytes",
    BudgetResource.COST_UNITS: "cost_units",
}


@dataclass(frozen=True, slots=True)
class QueryBudgetReservation:
    resource: BudgetResource
    reservation_ref: UUID | str
    amount: int


class QueryBudgetControllerPort(Protocol):
    def reserve(self, action: Mapping[str, Any]) -> tuple[QueryBudgetReservation, ...]: ...

    def settle(
        self,
        action: Mapping[str, Any],
        reservations: tuple[QueryBudgetReservation, ...],
        actual_usage: Mapping[str, int],
    ) -> None: ...
