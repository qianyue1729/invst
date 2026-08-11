"""Controlled CTX-01..CTX-06 handlers used by the T-003 harness tests."""

import json
from collections.abc import Mapping
from typing import Any
from uuid import UUID

from invst.app.alert_tracing_agent.runtime import (
    ActivationRuntimeContext,
    EphemeralRawCache,
)
from invst.application.ids import canonical_digest
from invst.application.ports import CanonicalRepository
from invst.contracts.tools import GatewayToolName


class FixtureContextPlane:
    def __init__(
        self,
        *,
        repository: CanonicalRepository,
        raw_cache: EphemeralRawCache,
        raw_records: Mapping[UUID, Mapping[str, Mapping[str, Any]]] | None = None,
        capability_schemas: Mapping[str, Mapping[str, Any]] | None = None,
        asset_semantics: Mapping[str, Any] | None = None,
    ) -> None:
        self._repository = repository
        self._raw_cache = raw_cache
        self._raw_records = {
            receipt_id: {selector: dict(record) for selector, record in records.items()}
            for receipt_id, records in (raw_records or {}).items()
        }
        self._capability_schemas = dict(capability_schemas or {})
        self._asset_semantics = dict(asset_semantics or {})

    def handlers(self) -> dict[str, Any]:
        return {
            GatewayToolName.GET_CASE_SNAPSHOT.value: self.get_case_snapshot,
            GatewayToolName.READ_EVIDENCE_SUBGRAPH.value: self.read_evidence_subgraph,
            GatewayToolName.READ_RAW_EVIDENCE_FRAGMENT.value: self.read_raw_fragment,
            GatewayToolName.GET_CAPABILITY_SCHEMA.value: self.get_capability_schema,
            GatewayToolName.COMPARE_CAPABILITY_SCHEMA.value: self.compare_capability_schema,
            GatewayToolName.GET_ASSET_SEMANTICS.value: self.get_asset_semantics,
        }

    def get_case_snapshot(
        self, payload: dict[str, Any], context: ActivationRuntimeContext
    ) -> dict[str, Any]:
        case = self._repository.case_snapshot(context.case_id)
        return {
            "data_source": "postgres_canonical",
            "case_id": str(context.case_id),
            "state_version": case["state_version"],
            "phase": case["sop_phase"],
            "commit_id": str(case["current_commit_id"]),
            "selectors": payload.get("selectors", []),
            "content_sha256": canonical_digest(
                [case["state_version"], case["sop_phase"], case["current_commit_id"]]
            ),
            "truncated": False,
        }

    def read_evidence_subgraph(
        self, payload: dict[str, Any], context: ActivationRuntimeContext
    ) -> dict[str, Any]:
        case = self._repository.case_snapshot(context.case_id)
        return {
            "data_source": "postgres_canonical",
            "commit_id": str(case["current_commit_id"]),
            "seed_entity_refs": payload["seed_entity_refs"],
            "entities": [],
            "relations": [],
            "content_sha256": canonical_digest(payload),
            "truncated": False,
        }

    def read_raw_fragment(
        self, payload: dict[str, Any], context: ActivationRuntimeContext
    ) -> dict[str, Any]:
        receipt_id = UUID(str(payload["receipt_id"]))
        records = self._raw_records[receipt_id]
        selected = {selector: records[selector] for selector in payload["record_selectors"]}
        content = json.dumps(selected, sort_keys=True, separators=(",", ":"))
        field_digests = {
            f"{selector}:{field_path}": canonical_digest(self._field_value(record, field_path))
            for selector, record in selected.items()
            for field_path in payload["field_paths"]
        }
        fragment = self._raw_cache.put(
            activation_id=context.activation_id,
            receipt_id=receipt_id,
            content_json_string=content,
            field_digests=field_digests,
        )
        context.pending_raw_handle = fragment.handle
        return {
            "fragment_handle": fragment.handle,
            "receipt_id": str(receipt_id),
            "content_sha256": fragment.content_sha256,
            "field_digests": field_digests,
            "record_count": len(selected),
            "truncated": False,
        }

    def get_capability_schema(
        self, payload: dict[str, Any], context: ActivationRuntimeContext
    ) -> dict[str, Any]:
        del context
        schema = self._capability_schemas[payload["capability_ref"]]
        return {
            "data_source": "capability_registry",
            "capability_ref": payload["capability_ref"],
            "schema": schema,
            "content_sha256": canonical_digest(schema),
        }

    def compare_capability_schema(
        self, payload: dict[str, Any], context: ActivationRuntimeContext
    ) -> dict[str, Any]:
        current = self.get_capability_schema(payload, context)
        verdict = (
            "COMPATIBLE"
            if current["content_sha256"] == payload["approved_schema_fingerprint"]
            else "POTENTIALLY_INCOMPATIBLE"
        )
        return {"compatibility": verdict, "structural_diff": []}

    def get_asset_semantics(
        self, payload: dict[str, Any], context: ActivationRuntimeContext
    ) -> dict[str, Any]:
        del context
        return {
            "asset_ref": payload["asset_ref"],
            "sections": payload["sections"],
            "semantics": self._asset_semantics,
            "content_sha256": canonical_digest(self._asset_semantics),
        }

    @staticmethod
    def _field_value(record: Mapping[str, Any], path: str) -> Any:
        value: Any = record
        for component in path.removeprefix("$.").split("."):
            value = value[component]
        return value
