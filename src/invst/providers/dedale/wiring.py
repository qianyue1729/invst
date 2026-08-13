"""Deployment wiring for the provider-backed DEDALE vertical slice.

The Provider and deterministic compiler intentionally expose different boundary
contracts.  This module is the thin composition layer that supplies pinned
capability metadata to the compiler and translates its provider-neutral
arguments into the DEDALE structured field-query contract.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from pathlib import Path
from typing import Any
from uuid import UUID

from invst.app.alert_tracing_agent.autonomy_ports import ProviderRuntimePorts
from invst.application.ids import canonical_digest
from invst.application.query_compiler import (
    CapabilityArgumentBindings,
    DeterministicQueryCompiler,
    EvidenceFieldMapping,
    ParentIntentCompilation,
    QueryBudgetSnapshot,
    QueryCapabilityMetadata,
    QueryCompilationRequest,
    QueryConnectionConstraints,
)
from invst.contracts.autonomy import (
    FrozenProviderQueryPlan,
    IntentCompilationKind,
    IntentCompilationResult,
)
from invst.contracts.compiler import IntentCompilerRequest
from invst.contracts.skills.planning import EntityType, InvestigationIntent
from invst.demo.dedale import DEDALE_SCENARIO_ID, parse_dedale_fields
from invst.providers.dedale.provider import (
    DedaleProvider,
    DedaleProviderCatalog,
    DedaleProviderSettings,
    authorized_scope_digest,
)
from invst.workers.query import QueryExecutionResult

_PUBLIC_SOURCE_ALIASES = {"system_logs_labels": "system_endpoint_events"}
_ACTIVITIES_BY_SOURCE = {
    "cicflowmeter_orange_servers": (
        "flow activity",
        "network activity",
        "network connection",
        "observe activity",
    ),
    "zeek_orange_dmz": (
        "dns activity",
        "flow activity",
        "network activity",
        "network connection",
        "observe activity",
    ),
    "cicflowmeter_orange_dmz": (
        "flow activity",
        "network activity",
        "network connection",
        "observe activity",
    ),
    "system_logs_syslog": (
        "authentication activity",
        "endpoint activity",
        "file activity",
        "observe activity",
        "process activity",
    ),
    "suricata_alerts": (
        "dns activity",
        "network activity",
        "network connection",
        "observe activity",
        "security alert context",
    ),
    "userbehaviour_logs": (
        "authentication activity",
        "observe activity",
        "user activity",
    ),
    "system_logs_labels": (
        "authentication activity",
        "endpoint activity",
        "file activity",
        "network activity",
        "observe activity",
        "process activity",
    ),
}
_EVIDENCE_TYPES = (
    "activity event",
    "authentication event",
    "dns event",
    "endpoint event",
    "file event",
    "flow event",
    "log event",
    "network event",
    "process event",
    "security event",
)
_PLAN_SCAN_ROWS = 25_000
_PLAN_SCAN_BYTES = 64 * 1024 * 1024
_COST_UNIT_BYTES = 8 * 1024 * 1024


def _public_source(source: str) -> str:
    return _PUBLIC_SOURCE_ALIASES.get(source, source)


class DedaleCatalogResolver:
    """Resolve exactly one immutable DEDALE catalog alert."""

    def __init__(self, provider: DedaleProvider) -> None:
        self._provider = provider

    def resolve(self, alert_ref: str | None = None):
        catalog = self._provider.read_catalog()
        if alert_ref is None:
            return catalog.baseline, catalog.alerts[0]
        descriptor = next((item for item in catalog.alerts if item.alert_ref == alert_ref), None)
        if descriptor is None:
            raise ValueError(f"unknown or unauthorized DEDALE alert_ref: {alert_ref}")
        return catalog.baseline, descriptor


class FrozenDedaleQueryAdapter:
    """Restore the frozen Pydantic contract at the generic QueryWorker boundary."""

    def __init__(self, provider: DedaleProvider) -> None:
        self._provider = provider

    @property
    def scan_history(self):
        return self._provider.scan_history

    def execute(self, query_plan: Mapping[str, Any]) -> QueryExecutionResult:
        plan = FrozenProviderQueryPlan.model_validate(query_plan)
        result = self._provider.execute(plan)
        records = list(result.records)[: plan.collection_scope.max_results]
        normalized_records = []
        for record in records:
            normalized = dict(record)
            parsed = parse_dedale_fields(record)
            for target, source in (
                ("ip", "ips"),
                ("process", "processes"),
                ("username", "usernames"),
                ("event_type", "event_types"),
            ):
                values = parsed[source]
                if values:
                    normalized[target] = values[0]
            normalized_records.append(normalized)
        projected = [
            {
                key: value
                for key, value in record.items()
                if key in set(plan.collection_scope.fields) | {"observation_ref"}
            }
            for record in normalized_records
        ]
        return QueryExecutionResult(
            records=projected,
            actual_cost_units=result.actual_cost_units,
            scanned_rows=result.scanned_rows,
            scanned_bytes=result.scanned_bytes,
        )


class DedaleIntentCompilerAdapter:
    """Supply pinned DEDALE metadata to the provider-neutral compiler."""

    def __init__(
        self,
        provider: DedaleProvider,
        *,
        settings: DedaleProviderSettings,
    ) -> None:
        self._provider = provider
        self._settings = settings
        self._compiler = DeterministicQueryCompiler()
        self._compiled: dict[UUID, tuple[InvestigationIntent, int, UUID | None]] = {}

    @property
    def intent_vocabulary(self) -> dict[str, list[str]]:
        return {
            "relation_or_activity": sorted(
                {
                    activity
                    for activities in _ACTIVITIES_BY_SOURCE.values()
                    for activity in activities
                }
            ),
            "expected_evidence_types": list(_EVIDENCE_TYPES),
        }

    def compile(self, request: IntentCompilerRequest) -> IntentCompilationResult:
        catalog = self._provider.read_catalog()
        descriptor = catalog.alerts[0]
        if request.capability_snapshot_ref != catalog.baseline.capability_snapshot_ref:
            raise PermissionError("compiler request changed the pinned capability snapshot")

        source_names = tuple(self._settings.allowed_sources)
        source_refs = tuple(descriptor.allowed_data_source_refs)
        if len(source_names) != len(source_refs):
            raise RuntimeError("DEDALE source metadata does not match descriptor authority")
        source_by_ref = dict(zip(source_refs, source_names, strict=True))
        # The shared compiler requires capability refs to be unique.  DEDALE exposes one
        # capability over several authorized sources, so its pinned endpoint projection is
        # the single compiler asset; source fan-out remains a Provider implementation detail.
        selected_source = (
            "system_logs_labels"
            if "system_logs_labels" in source_names
            else self._settings.alert_source
        )
        selected_source_ref = source_refs[source_names.index(selected_source)]
        capabilities = [self._capability(selected_source_ref, selected_source)]
        parent = None
        parent_ref = request.parent_intent_and_feedback.intent_ref
        if parent_ref is not None:
            parent_state = self._compiled.get(parent_ref)
            if parent_state is not None:
                parent_intent, max_results, feedback_ref = parent_state
                if request.parent_intent_and_feedback.feedback_ref != feedback_ref:
                    raise PermissionError("compiler refinement feedback does not match its parent")
                parent = ParentIntentCompilation(
                    intent_ref=parent_ref,
                    intent=parent_intent,
                    max_results=max_results,
                    feedback_ref=feedback_ref,
                )
            # An Agent may cite a stale or unrelated Intent as a narrowing parent. Keep that
            # semantic error inside the deterministic compiler boundary: with parent=None it
            # returns typed UNCOMPILABLE refinement feedback instead of terminating the Case.

        compiled = self._compiler.compile(
            QueryCompilationRequest(
                intent_ref=request.intent_ref,
                intent=request.intent,
                provider_baseline=catalog.baseline,
                alert_descriptor=descriptor,
                asset_ref=request.asset_ref,
                capability_snapshot_ref=request.capability_snapshot_ref,
                capabilities=capabilities,
                connection_constraints=QueryConnectionConstraints(
                    connection_constraint_ref=request.connection_constraint_ref,
                    read_only=True,
                    authorized_data_source_refs=list(descriptor.allowed_data_source_refs),
                    authorized_capability_refs=list(descriptor.allowed_capability_refs),
                    authorized_fields=list(descriptor.allowed_fields),
                    allowed_time_range=descriptor.allowed_time_range,
                ),
                budget=QueryBudgetSnapshot(
                    budget_view_ref=request.budget_view_ref,
                    calls_remaining=self._settings.max_calls,
                    rows_remaining=self._settings.max_rows,
                    bytes_remaining=self._settings.max_bytes,
                    cost_units_remaining=self._settings.max_cost_units,
                ),
                parent=parent,
            )
        )
        if compiled.kind is IntentCompilationKind.REFINE:
            assert compiled.refinement_feedback is not None
            self._compiled[request.intent_ref] = (
                request.intent,
                0,
                compiled.refinement_feedback.feedback.feedback_id,
            )
            return compiled

        assert compiled.frozen_query_plan is not None
        plan = self._adapt_plan(
            compiled.frozen_query_plan,
            request.intent,
            source_by_ref=source_by_ref,
        )
        self._compiled[request.intent_ref] = (
            request.intent,
            plan.collection_scope.max_results,
            None,
        )
        return compiled.model_copy(update={"frozen_query_plan": plan})

    def _capability(self, source_ref: UUID, source_name: str) -> QueryCapabilityMetadata:
        bindings = CapabilityArgumentBindings(
            data_source="source_ref",
            entities="entity_anchors",
            start="start_time",
            end="end_time",
            fields="selected_fields",
            max_results="result_limit",
        )
        properties: dict[str, Any] = {
            "source_ref": {"type": "string"},
            "entity_anchors": {"type": "array"},
            "start_time": {"type": "string"},
            "end_time": {"type": "string"},
            "selected_fields": {"type": "array"},
            "result_limit": {"type": "integer"},
        }
        fields = [
            "timestamp",
            "host",
            "ip",
            "process",
            "username",
            "event_type",
            "event_id",
            "summary",
            "source",
        ]
        return QueryCapabilityMetadata(
            capability_snapshot_ref=self._provider.baseline.capability_snapshot_ref,
            capability_ref=self._provider.capability_ref,
            data_source_ref=source_ref,
            supported_activities=sorted(
                {
                    activity
                    for activities in _ACTIVITIES_BY_SOURCE.values()
                    for activity in activities
                }
            ),
            supported_entity_types=list(EntityType),
            evidence_field_mappings=[
                EvidenceFieldMapping(evidence_type=item, provider_fields=fields)
                for item in _EVIDENCE_TYPES
            ],
            argument_bindings=bindings,
            input_schema={
                "type": "object",
                "properties": properties,
                "required": list(properties),
                "additionalProperties": False,
            },
            output_schema={"type": "array", "items": {"type": "object"}},
            result_schema_ref=self._provider.result_schema_ref,
            record_paths=["$[*]"],
            read_only=True,
            read_only_declaration_ref=self._provider.read_only_declaration_ref,
            available_time_range=self._provider.read_catalog().alerts[0].allowed_time_range,
            max_window_seconds=15 * 60,
            max_entities=100,
            max_results=self._settings.max_results,
            max_rows_per_call=self._settings.max_rows,
            estimated_rows_per_entity_hour=100,
            bytes_per_row=max(1, self._settings.max_bytes // self._settings.max_results),
            cost_units_per_call=self._settings.max_cost_units,
        )

    def _adapt_plan(
        self,
        plan: FrozenProviderQueryPlan,
        intent: InvestigationIntent,
        *,
        source_by_ref: Mapping[UUID, str],
    ) -> FrozenProviderQueryPlan:
        generic_source = UUID(str(plan.arguments["source_ref"]))
        compiler_source = source_by_ref.get(generic_source)
        if compiler_source is None:
            raise PermissionError("compiler selected a DEDALE source outside the descriptor")
        requested_activity = intent.relation_or_activity.strip().lower()
        matched_sources = [
            source
            for source in source_by_ref.values()
            if requested_activity in _ACTIVITIES_BY_SOURCE.get(source, ())
        ]
        selected_sources = matched_sources or [compiler_source]
        arguments: dict[str, Any] = {
            "sources": sorted({_public_source(source) for source in selected_sources})
        }
        entity_arguments = {
            EntityType.HOST: "hosts",
            EntityType.IP: "ips",
            EntityType.PROCESS: "processes",
            EntityType.ACCOUNT: "usernames",
        }
        for entity in intent.target_entities:
            key = entity_arguments.get(entity.entity_type, "text_terms")
            arguments.setdefault(key, []).append(entity.canonical_value)
        for key in arguments:
            if isinstance(arguments[key], list):
                arguments[key] = sorted(set(arguments[key]))

        payload = plan.model_dump(mode="json")
        collection_scope = dict(payload["collection_scope"])
        collection_scope["max_results"] = min(int(collection_scope["max_results"]), 3)
        scan_rows = min(self._settings.max_rows, _PLAN_SCAN_ROWS)
        scan_bytes = min(self._settings.max_bytes, _PLAN_SCAN_BYTES)
        scan_cost_units = min(
            self._settings.max_cost_units,
            max(1, (scan_bytes + _COST_UNIT_BYTES - 1) // _COST_UNIT_BYTES),
        )
        payload.update(
            {
                "authorized_scope_digest": authorized_scope_digest(
                    self._provider.read_catalog().alerts[0]
                ),
                "schema_fingerprint": self._provider.schema_fingerprint,
                "arguments": arguments,
                "collection_scope": collection_scope,
                # DEDALE separates the returned-record bound from the physical scan bound.
                # Reserve a bounded per-action slice instead of the entire Case allowance so
                # an empty Receipt can be followed by another independently planned query.
                "estimated_usage": {
                    "calls": 1,
                    "rows": scan_rows,
                    "bytes": scan_bytes,
                    "cost_units": scan_cost_units,
                },
            }
        )
        payload.pop("plan_digest", None)
        payload["plan_digest"] = canonical_digest(payload)
        return FrozenProviderQueryPlan.model_validate(payload)


def create_runtime_ports() -> ProviderRuntimePorts:
    """Create the deployable DEDALE catalog/compiler/query composition."""

    configured = os.getenv("INVST_DEDALE_DATASET_ROOT", "").strip()
    root = (
        Path(configured)
        if configured
        else Path(__file__).resolve().parents[4] / ".demo" / "datasets" / DEDALE_SCENARIO_ID
    )
    settings = DedaleProviderSettings()
    provider = DedaleProvider(root, settings=settings)
    # Resolve the catalog now so missing/corrupt partitions fail before PostgreSQL or model use.
    provider.read_catalog()
    return ProviderRuntimePorts(
        catalog=DedaleCatalogResolver(provider),
        compiler=DedaleIntentCompilerAdapter(provider, settings=settings),
        query=FrozenDedaleQueryAdapter(provider),
    )


def evaluation_catalog(provider: DedaleProvider) -> DedaleProviderCatalog:
    """Narrow helper kept for callers that need the immutable catalog snapshot."""

    return provider.read_catalog()


__all__ = [
    "DedaleCatalogResolver",
    "DedaleIntentCompilerAdapter",
    "FrozenDedaleQueryAdapter",
    "create_runtime_ports",
]
