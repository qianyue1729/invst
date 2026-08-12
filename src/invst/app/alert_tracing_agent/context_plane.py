"""Controlled CTX-01..CTX-06 handlers used by the T-003 harness tests."""

import json
from collections.abc import Mapping
from typing import Any
from uuid import UUID

from invst.app.alert_tracing_agent.runtime import (
    ActivationRuntimeContext,
    EphemeralRawCache,
)
from invst.application.ids import canonical_digest, new_uuid7
from invst.application.ports import CanonicalRepository
from invst.contracts.base import TimeRange
from invst.contracts.enums import SopPhase
from invst.contracts.skills.common import (
    AccessScope,
    ActivationBudget,
    AssetContext,
    PhaseBudget,
    PhaseInvocationContext,
    RuntimeTaskEnvelope,
)
from invst.contracts.tools import GatewayToolName
from invst.domain.case import ALLOWED_ACTIONS_BY_PHASE

PHASE_CONTRACT_BY_PHASE = {
    SopPhase.ADAPTING: "capability-adaptation.v1",
    SopPhase.PLANNING: "frontier-planning.v1",
    SopPhase.REVIEWING: "evidence-review.v1",
    SopPhase.CONCLUDING: "case-conclusion.v1",
}


class RepositoryRuntimeEnvelopeBuilder:
    """Build the exported runtime contract from canonical repository state."""

    def __init__(
        self,
        *,
        repository: CanonicalRepository,
        activation: Mapping[str, Any],
        asset_context: AssetContext,
        task: Mapping[str, Any],
        input_token_limit: int,
        output_token_limit: int,
        raw_record_limit: int,
    ) -> None:
        self._repository = repository
        self._activation = dict(activation)
        self._asset_context = asset_context
        self._task = dict(task)
        self._input_token_limit = input_token_limit
        self._output_token_limit = output_token_limit
        self._raw_record_limit = raw_record_limit

    def build(self, state: Any, context: ActivationRuntimeContext) -> RuntimeTaskEnvelope:
        case = self._repository.case_snapshot(state.case_id)
        receipts = self._repository.receipts_for_case(state.case_id)
        prompt_phase = context.finalization_phase or state.phase
        try:
            phase_contract = PHASE_CONTRACT_BY_PHASE[prompt_phase]
        except KeyError as error:
            raise RuntimeError(
                f"phase {prompt_phase.value} has no model invocation contract"
            ) from error
        round_id = UUID(str(receipts[-1]["round_id"])) if receipts else None
        control = PhaseInvocationContext(
            invocation_id=new_uuid7(),
            task_id=UUID(str(self._activation["task_id"])),
            subagent_thread_id=UUID(str(self._activation["subagent_thread_id"])),
            activation_id=state.activation_id,
            canonical_phase=state.phase,
            state_version=state.state_version,
            phase_contract=phase_contract,
            autonomy_policy_version=str(case["autonomy_policy_version_id"]),
            case_id=state.case_id,
            round_id=round_id,
            commit_id=state.commit_id,
            tree_version=int(case["current_commit_seq"]),
            graph_version=int(case["current_commit_seq"]),
            asset_context=self._asset_context,
            access_scope=AccessScope(
                deployment_id=UUID(str(case["deployment_id"])),
                data_source_instance_ids=[UUID(str(case["alert_source_instance_id"]))],
                allowed_receipt_ids=[UUID(str(item["receipt_id"])) for item in receipts],
                allowed_time_range=TimeRange(
                    start=case["allowed_time_start"], end=case["allowed_time_end"]
                ),
            ),
            budget=PhaseBudget(
                input_tokens_remaining=max(0, self._input_token_limit - context.input_tokens_used),
                output_tokens_max=self._output_token_limit,
                context_tool_calls_remaining=context.tool_calls_remaining,
                raw_records_remaining=self._raw_record_limit,
            ),
            allowed_actions=sorted(
                ALLOWED_ACTIONS_BY_PHASE[state.phase], key=lambda item: item.value
            ),
            activation_budget=ActivationBudget(
                model_steps_remaining=context.model_steps_remaining,
                tool_calls_remaining=context.tool_calls_remaining,
                wall_time_ms_remaining=context.wall_time_ms_remaining,
            ),
            task=self._task,
            output_schema="activation-final.v1",
        )
        return RuntimeTaskEnvelope(control=control)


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
