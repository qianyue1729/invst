"""Finite idempotent budget accounts and immutable ledger entries."""

from dataclasses import dataclass
from enum import StrEnum
from threading import RLock


class BudgetResource(StrEnum):
    CALLS = "CALLS"
    ROWS = "ROWS"
    BYTES = "BYTES"
    COST_UNITS = "COST_UNITS"
    TOKENS = "TOKENS"
    WALL_TIME_MS = "WALL_TIME_MS"
    ACTIONS = "ACTIONS"


@dataclass(frozen=True, slots=True)
class LedgerEntry:
    effect_key: str
    kind: str
    amount: int
    reserved_after: int
    consumed_after: int


class BudgetExceeded(ValueError):
    pass


class BudgetAccount:
    def __init__(self, resource: BudgetResource, limit: int) -> None:
        if limit <= 0:
            raise ValueError("budget limit must be positive")
        self.resource = resource
        self.limit = limit
        self.reserved = 0
        self.consumed = 0
        self._reservation_amounts: dict[str, int] = {}
        self._active_reservations: set[str] = set()
        self._settlements: dict[str, tuple[str, int]] = {}
        self._ledger: list[LedgerEntry] = []
        self._lock = RLock()

    @property
    def ledger(self) -> tuple[LedgerEntry, ...]:
        return tuple(self._ledger)

    def reserve(self, effect_key: str, amount: int) -> None:
        if amount <= 0:
            raise ValueError("reservation must be positive")
        with self._lock:
            if effect_key in self._reservation_amounts:
                if self._reservation_amounts[effect_key] != amount:
                    raise ValueError("idempotency key reused with different reservation")
                return
            if self.consumed + self.reserved + amount > self.limit:
                raise BudgetExceeded(self.resource.value)
            self._reservation_amounts[effect_key] = amount
            self._active_reservations.add(effect_key)
            self.reserved += amount
            self._append(effect_key, "RESERVE", amount)

    def settle(self, reservation_key: str, actual: int, effect_key: str) -> None:
        if actual < 0:
            raise ValueError("actual usage cannot be negative")
        with self._lock:
            existing = self._settlements.get(effect_key)
            if existing is not None:
                if existing != (reservation_key, actual):
                    raise ValueError("idempotency key reused with different settlement")
                return
            if reservation_key not in self._active_reservations:
                raise ValueError("reservation is missing or already settled")
            reserved = self._reservation_amounts[reservation_key]
            self._active_reservations.remove(reservation_key)
            self.reserved -= reserved
            if self.consumed + self.reserved + actual > self.limit:
                self._active_reservations.add(reservation_key)
                self.reserved += reserved
                raise BudgetExceeded(self.resource.value)
            self.consumed += actual
            self._settlements[effect_key] = (reservation_key, actual)
            self._append(effect_key, "CONSUME", actual)
            if reserved > actual:
                self._append(effect_key + ":release", "RELEASE", reserved - actual)

    def recompute(self) -> tuple[int, int]:
        active_reserved = sum(
            self._reservation_amounts[key] for key in self._active_reservations
        )
        consumed = sum(entry.amount for entry in self._ledger if entry.kind == "CONSUME")
        return active_reserved, consumed

    def _append(self, effect_key: str, kind: str, amount: int) -> None:
        self._ledger.append(
            LedgerEntry(effect_key, kind, amount, self.reserved, self.consumed)
        )
