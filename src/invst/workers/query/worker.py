"""Lease one query action, execute a read-only fake and persist its Receipt."""

import json
from collections.abc import Mapping
from typing import Any, Protocol

from invst.application.ids import canonical_digest
from invst.application.ports import CanonicalRepository


class ReadonlyQueryProvider(Protocol):
    def execute(self, query_plan: Mapping[str, Any]) -> list[dict[str, Any]]: ...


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
        owner: str = "query-worker-1",
    ) -> None:
        self._repository = repository
        self._mcp = mcp
        self._object_store = object_store
        self._kms = kms
        self._owner = owner

    def run_next_action(self) -> dict[str, Any] | None:
        action = self._repository.claim_next_action(self._owner)
        if action is None:
            return None
        records = self._mcp.execute(action["query_plan_json"])
        payload = json.dumps(records, sort_keys=True, separators=(",", ":")).encode()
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
            )
        )
