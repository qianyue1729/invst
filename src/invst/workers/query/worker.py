"""Lease one query action, execute a read-only fake and persist its Receipt."""

import json
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Protocol
from uuid import UUID

from invst.application.ids import canonical_digest
from invst.application.ports import CanonicalRepository
from invst.workers.query.budget import QueryBudgetControllerPort


@dataclass(frozen=True, slots=True)
class QueryExecutionResult:
    records: list[dict[str, Any]]
    actual_cost_units: int
    scanned_rows: int | None = None
    scanned_bytes: int | None = None

    def __post_init__(self) -> None:
        if self.actual_cost_units < 0:
            raise ValueError("actual query cost cannot be negative")
        if self.scanned_rows is not None and self.scanned_rows < len(self.records):
            raise ValueError("scanned rows cannot be smaller than returned rows")
        if self.scanned_bytes is not None and self.scanned_bytes < 0:
            raise ValueError("scanned bytes cannot be negative")


class ReadonlyQueryProvider(Protocol):
    def execute(self, query_plan: Mapping[str, Any]) -> QueryExecutionResult: ...


class ImmutableObjectProvider(Protocol):
    def put_immutable(self, *, key: str, payload: bytes) -> dict[str, Any]: ...


class EnvelopeKeyProvider(Protocol):
    def wrap_for_test(self, *, plaintext_sha256: str) -> dict[str, str]: ...


class QueryWorker:
    def __init__(
        self,
        repository: CanonicalRepository,
        mcp: ReadonlyQueryProvider,
        object_store: ImmutableObjectProvider,
        kms: EnvelopeKeyProvider,
        *,
        budget: QueryBudgetControllerPort,
        owner: str = "query-worker-1",
    ) -> None:
        self._repository = repository
        self._mcp = mcp
        self._object_store = object_store
        self._kms = kms
        self._budget = budget
        self._owner = owner

    def run_next_action(self, *, case_id: UUID | None = None) -> dict[str, Any] | None:
        action = self._repository.claim_next_action(self._owner, case_id=case_id)
        if action is None:
            return None
        reservations = self._budget.reserve(action)
        try:
            execution = self._mcp.execute(action["query_plan_json"])
        except Exception as error:
            estimated = action["query_plan_json"]["estimated_usage"]
            self._budget.settle(
                action,
                reservations,
                {
                    "calls": 1,
                    "rows": 0,
                    "bytes": 0,
                    "cost_units": int(estimated["cost_units"]),
                },
            )
            self._repository.fail_action(
                attempt_id=action["attempt_id"],
                error_code=_provider_error_code(error),
            )
            raise
        records = execution.records
        payload = json.dumps(records, sort_keys=True, separators=(",", ":")).encode()
        actual_usage = {
            "calls": 1,
            "rows": execution.scanned_rows or len(records),
            "bytes": execution.scanned_bytes or len(payload),
            "cost_units": execution.actual_cost_units,
        }
        self._budget.settle(
            action,
            reservations,
            actual_usage,
        )
        object_key = f"case/{action['case_id']}/attempt/{action['attempt_id']}/raw"
        metadata = self._object_store.put_immutable(key=object_key, payload=payload)
        metadata.update(self._kms.wrap_for_test(plaintext_sha256=metadata["plaintext_sha256"]))
        record_index = [
            {
                "record_selector": f"record:{index}",
                "record_digest": canonical_digest(record),
                "field_paths": sorted(f"$.{key}" for key in record),
            }
            for index, record in enumerate(records)
        ]
        return dict(
            self._repository.complete_action(
                attempt_id=action["attempt_id"],
                object_metadata=metadata,
                record_index=record_index,
                actual_usage=actual_usage,
            )
        )


def _provider_error_code(error: BaseException) -> str:
    status_code = getattr(error, "status_code", None)
    response_status = getattr(getattr(error, "response", None), "status_code", None)
    message = str(error).casefold()
    if status_code == 403 or response_status == 403 or "403" in message:
        return "PROVIDER_HTTP_403"
    if isinstance(error, TimeoutError) or "timeout" in type(error).__name__.casefold():
        return "PROVIDER_TIMEOUT"
    return "PROVIDER_ERROR"
