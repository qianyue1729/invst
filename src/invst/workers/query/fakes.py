"""Deterministic T-002 compiler, read-only MCP, object store and KMS fakes."""

import json
from collections.abc import Mapping
from threading import RLock
from typing import Any

from invst.application.ids import canonical_digest
from invst.workers.query.worker import QueryExecutionResult


class FakeIntentCompiler:
    def compile_entry_path(self, case: Mapping[str, Any]) -> dict[str, Any]:
        return {
            "contract_version": "compiled-query-plan.v1",
            "capability_ref": "fake.read_security_events",
            "schema_fingerprint": "f" * 64,
            "read_only_proof": {"declaration_ref": "fake:readonly", "verdict": "VERIFIED"},
            "arguments": {"target_host": "host-b"},
            "collection_scope": {
                "entities": ["host-b"],
                "start": str(case["allowed_time_start"]),
                "end": str(case["allowed_time_end"]),
                "fields": ["timestamp", "source", "destination"],
                "max_results": 10,
            },
            "estimated_usage": {"calls": 1, "rows": 2, "bytes": 4096, "cost_units": 1},
        }


class FakeReadonlyMcp:
    def execute(self, query_plan: Mapping[str, Any]) -> QueryExecutionResult:
        if query_plan["read_only_proof"]["verdict"] != "VERIFIED":
            raise PermissionError("query plan is not proven read-only")
        return QueryExecutionResult(
            records=[
                {
                    "timestamp": "2026-08-11T00:10:00Z",
                    "source_type": "IP",
                    "source": "203.0.113.9",
                    "destination_type": "HOST",
                    "destination": "host-a",
                    "activity": "network_connection",
                },
                {
                    "timestamp": "2026-08-11T00:20:00Z",
                    "source_type": "HOST",
                    "source": "host-a",
                    "destination_type": "HOST",
                    "destination": "host-b",
                    "activity": "remote_session",
                },
            ],
            actual_cost_units=1,
        )


class FakeObjectStore:
    def __init__(self) -> None:
        self._objects: dict[str, bytes] = {}
        self._lock = RLock()

    def put_immutable(self, *, key: str, payload: bytes) -> dict[str, Any]:
        with self._lock:
            if key in self._objects and self._objects[key] != payload:
                raise ValueError("immutable object key collision")
            self._objects[key] = payload
            return {
                "internal_object_locator": key,
                "plaintext_sha256": canonical_digest(json.loads(payload)),
                "ciphertext_sha256": canonical_digest(["fake-ciphertext", payload.hex()]),
                "size_bytes": len(payload),
                "schema_fingerprint": "f" * 64,
            }

    def get_internal(self, locator: str) -> bytes:
        with self._lock:
            return self._objects[locator]


class FakeKms:
    def wrap_for_test(self, *, plaintext_sha256: str) -> dict[str, str]:
        return {
            "wrapped_dek": f"fake-wrapped:{plaintext_sha256[:16]}",
            "kek_ref": "fake-kms/deployment-key",
            "encryption_algorithm": "FAKE_TEST_ONLY",
        }
