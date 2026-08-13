from collections.abc import Iterable
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

import pytest

from invst.application.query_compiler import (
    CapabilityArgumentBindings,
    EvidenceFieldMapping,
    QueryBudgetSnapshot,
    QueryCapabilityMetadata,
    QueryCompilationRequest,
    QueryConnectionConstraints,
)
from invst.contracts.autonomy import ProviderAlertDescriptor, ProviderBaselineVersion
from invst.contracts.compiler import CompilerAssetRef
from invst.contracts.skills.planning import EntityType, InvestigationIntent, TargetEntity

NOW = datetime(2026, 8, 13, 10, tzinfo=UTC)
SNAPSHOT_REF = UUID("00000000-0000-4000-8000-000000000001")
SOURCE_A = UUID("00000000-0000-4000-8000-000000000002")
SOURCE_B = UUID("00000000-0000-4000-8000-000000000003")
INTENT_REF = UUID("00000000-0000-4000-8000-000000000004")
GAP_REF = UUID("00000000-0000-4000-8000-000000000005")


def target(
    entity_type: EntityType = EntityType.HOST,
    value: str = "node-alpha",
    source_ref: str = "claim:alpha",
) -> TargetEntity:
    return TargetEntity.model_validate(
        {
            "entity_type": entity_type,
            "canonical_value": value,
            "source_ref": source_ref,
        }
    )


def intent(
    *,
    entities: Iterable[TargetEntity] | None = None,
    start: datetime | None = None,
    end: datetime | None = None,
    evidence_types: Iterable[str] = ("activity_event",),
    activity: str = "observe_activity",
    parent_ref: UUID | None = None,
    gap_ref: UUID = GAP_REF,
) -> InvestigationIntent:
    return InvestigationIntent.model_validate(
        {
            "client_ref": "intent:semantic",
            "gap_ref": gap_ref,
            "target_entities": list(entities or [target()]),
            "relation_or_activity": activity,
            "time_semantics": {
                "start": start or NOW,
                "end": end or NOW + timedelta(minutes=15),
                "anchor_refs": [],
            },
            "expected_evidence_types": list(evidence_types),
            "reason": "Fill the current evidence gap",
            "priority": 1,
            "narrowing_parent_intent_ref": parent_ref,
            "narrowing_claim": {"narrowed_dimensions": [], "unchanged_dimensions": []},
        }
    )


def capability(
    *,
    capability_ref: str = "capability:events:read",
    data_source_ref: UUID = SOURCE_A,
    entity_types: Iterable[EntityType] = tuple(EntityType),
    activities: Iterable[str] = ("observe_activity",),
    mappings: Iterable[EvidenceFieldMapping | dict[str, Any]] | None = None,
    read_only: bool = True,
    declaration_ref: str | None = "declaration:readonly:v1",
    max_window_seconds: int = 3600,
    max_entities: int = 100,
    max_results: int = 1000,
    rows_per_hour: int = 12,
    bytes_per_row: int = 100,
    cost_units_per_call: int = 1,
    available_start: datetime | None = None,
    schema_suffix: str = "v1",
) -> QueryCapabilityMetadata:
    bindings = CapabilityArgumentBindings(
        data_source="source",
        entities="anchors",
        start="from_time",
        end="until_time",
        fields="projection",
        max_results="limit",
    )
    properties: dict[str, Any] = {
        "source": {"type": "string"},
        "anchors": {"type": "array"},
        "from_time": {"type": "string"},
        "until_time": {"type": "string"},
        "projection": {"type": "array"},
        "limit": {"type": "integer"},
        "mode": {"type": "string"},
    }
    return QueryCapabilityMetadata.model_validate(
        {
            "capability_snapshot_ref": SNAPSHOT_REF,
            "capability_ref": capability_ref,
            "data_source_ref": data_source_ref,
            "supported_activities": list(activities),
            "supported_entity_types": list(entity_types),
            "evidence_field_mappings": list(
                mappings
                or [
                    EvidenceFieldMapping(
                        evidence_type="activity_event",
                        provider_fields=["event.time", "event.kind"],
                    )
                ]
            ),
            "argument_bindings": bindings,
            "fixed_arguments": {"mode": "bounded"},
            "input_schema": {
                "type": "object",
                "properties": properties,
                "required": list(properties),
                "additionalProperties": False,
                "$id": f"input:{schema_suffix}",
            },
            "output_schema": {"type": "array", "$id": f"output:{schema_suffix}"},
            "result_schema_ref": f"schema:events:{schema_suffix}",
            "record_paths": ["$[*]"],
            "read_only": read_only,
            "read_only_declaration_ref": declaration_ref,
            "available_time_range": (
                {
                    "start": available_start,
                    "end": NOW + timedelta(hours=2),
                }
                if available_start is not None
                else None
            ),
            "max_window_seconds": max_window_seconds,
            "max_entities": max_entities,
            "max_results": max_results,
            "max_rows_per_call": 100,
            "estimated_rows_per_entity_hour": rows_per_hour,
            "bytes_per_row": bytes_per_row,
            "cost_units_per_call": cost_units_per_call,
        }
    )


def compilation_request(
    *,
    investigation_intent: InvestigationIntent | None = None,
    capabilities: Iterable[QueryCapabilityMetadata] | None = None,
    initial_entities: Iterable[TargetEntity] | None = None,
    additional_anchors: Iterable[TargetEntity] = (),
    allowed_sources: Iterable[UUID] = (SOURCE_A,),
    connection_sources: Iterable[UUID] = (),
    allowed_capabilities: Iterable[str] = ("capability:events:read",),
    connection_capabilities: Iterable[str] = (),
    allowed_fields: Iterable[str] = ("event.time", "event.kind"),
    connection_fields: Iterable[str] = (),
    connection_read_only: bool = True,
    budget: QueryBudgetSnapshot | None = None,
    parent: Any = None,
    intent_ref: UUID = INTENT_REF,
) -> QueryCompilationRequest:
    resolved_intent = investigation_intent or intent()
    resolved_capabilities = list(capabilities or [capability()])
    baseline = ProviderBaselineVersion.model_validate(
        {
            "provider_baseline_ref": "baseline:generic:v1",
            "provider_id": "generic-provider",
            "dataset_id": "generic-dataset",
            "dataset_version": "1",
            "catalog_version": "1",
            "query_contract_version": "1",
            "catalog_digest": "a" * 64,
            "capability_snapshot_ref": SNAPSHOT_REF,
            "query_capability_refs": list(allowed_capabilities),
            "scope_semantics_version": "scope-v1",
            "provenance_refs": [],
            "read_only": True,
            "status": "DEPLOYED",
            "content_digest": "b" * 64,
        }
    )
    descriptor = ProviderAlertDescriptor.model_validate(
        {
            "provider_baseline_ref": baseline.provider_baseline_ref,
            "alert_ref": "alert:generic:1",
            "alert_version": "1",
            "descriptor_digest": "c" * 64,
            "source_instance_ref": UUID("00000000-0000-4000-8000-000000000006"),
            "status": "OPEN",
            "severity": "MEDIUM",
            "external_claim": {
                "claim_ref": "claim:alpha",
                "claim_type": "SECURITY_ALERT",
                "title": "Generic activity",
                "summary": "Activity requires bounded investigation.",
                "occurred_at": NOW,
                "attributes": {},
            },
            "allowed_time_range": {
                "start": NOW - timedelta(hours=1),
                "end": NOW + timedelta(hours=1),
            },
            "initial_entities": list(initial_entities or [target()]),
            "allowed_data_source_refs": list(allowed_sources),
            "allowed_capability_refs": list(allowed_capabilities),
            "allowed_fields": list(allowed_fields),
            "known_coverage_limits": [],
        }
    )
    constraints = QueryConnectionConstraints(
        connection_constraint_ref="connection:case:readonly",
        read_only=connection_read_only,
        authorized_data_source_refs=list(connection_sources),
        authorized_capability_refs=list(connection_capabilities),
        authorized_fields=list(connection_fields),
        additional_entity_anchors=list(additional_anchors),
    )
    return QueryCompilationRequest(
        intent_ref=intent_ref,
        intent=resolved_intent,
        provider_baseline=baseline,
        alert_descriptor=descriptor,
        asset_ref=CompilerAssetRef.model_validate(
            {"mode": "APPROVED", "version_or_digest": "asset-v1"}
        ),
        capability_snapshot_ref=SNAPSHOT_REF,
        capabilities=resolved_capabilities,
        connection_constraints=constraints,
        budget=budget
        or QueryBudgetSnapshot(
            budget_view_ref="budget:case:1",
            calls_remaining=10,
            rows_remaining=1000,
            bytes_remaining=1_000_000,
            cost_units_remaining=100,
        ),
        parent=parent,
    )


@pytest.fixture
def make_request():
    return compilation_request
