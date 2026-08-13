from uuid import UUID

import pytest
from pydantic import ValidationError

from invst.application.query_compiler import (
    DeterministicQueryCompiler,
    EvidenceFieldMapping,
)
from invst.contracts.autonomy import IntentCompilationKind
from invst.contracts.skills.planning import EntityType, InvestigationIntent

from .conftest import SOURCE_A, SOURCE_B, capability, intent, target


def test_capability_metadata_selects_source_fields_and_readonly_plan(make_request) -> None:
    expensive = capability(
        capability_ref="capability:wide:read",
        data_source_ref=SOURCE_A,
        rows_per_hour=40,
        cost_units_per_call=4,
    )
    efficient = capability(
        capability_ref="capability:focused:read",
        data_source_ref=SOURCE_B,
        mappings=[
            EvidenceFieldMapping(
                evidence_type="activity_event",
                provider_fields=["record.category", "record.occurred_at"],
            )
        ],
        rows_per_hour=8,
        cost_units_per_call=1,
    )
    request = make_request(
        capabilities=[expensive, efficient],
        allowed_sources=[SOURCE_A, SOURCE_B],
        allowed_capabilities=[expensive.capability_ref, efficient.capability_ref],
        allowed_fields=[
            "event.time",
            "event.kind",
            "record.category",
            "record.occurred_at",
        ],
    )

    result = DeterministicQueryCompiler().compile(request)

    assert result.kind is IntentCompilationKind.COMPILED
    plan = result.frozen_query_plan
    assert plan is not None
    assert plan.capability_ref == efficient.capability_ref
    assert plan.arguments["source"] == str(SOURCE_B)
    assert plan.collection_scope.fields == ["record.category", "record.occurred_at"]
    assert plan.read_only_proof.verdict == "VERIFIED"
    assert plan.schema_fingerprint != plan.authorized_scope_digest


@pytest.mark.parametrize(
    "entity_type,value",
    [
        (EntityType.HOST, "node-zeta"),
        (EntityType.IP, "198.51.100.8"),
        (EntityType.ACCOUNT, "account-zeta"),
        (EntityType.PROCESS, "process-zeta"),
        (EntityType.FILE, "file-zeta"),
        (EntityType.URL, "https://example.invalid/resource"),
    ],
)
def test_supported_entity_types_compile_from_metadata(
    make_request,
    entity_type: EntityType,
    value: str,
) -> None:
    anchor = target(entity_type, value, f"fact:{entity_type.value.lower()}")
    request = make_request(
        investigation_intent=intent(entities=[anchor]),
        initial_entities=[anchor],
    )

    result = DeterministicQueryCompiler().compile(request)

    assert result.kind is IntentCompilationKind.COMPILED
    assert result.frozen_query_plan is not None
    assert result.frozen_query_plan.collection_scope.entities == [f"{entity_type.value}:{value}"]


@pytest.mark.parametrize(
    "illegal_key,illegal_value",
    [
        ("provider", "chosen-provider"),
        ("fields", ["raw.field"]),
        ("dsl", "expression"),
        ("data_source", "chosen-source"),
        ("partition", "chosen-partition"),
    ],
)
def test_platform_parameters_are_not_valid_intent_fields(
    illegal_key: str,
    illegal_value: object,
) -> None:
    payload = intent().model_dump(mode="json")
    payload[illegal_key] = illegal_value

    with pytest.raises(ValidationError, match="Extra inputs are not permitted"):
        InvestigationIntent.model_validate(payload)


def test_values_are_derived_without_scenario_constants(make_request) -> None:
    anchor = target(EntityType.IP, "203.0.113.77", "observation:dynamic")
    request = make_request(
        investigation_intent=intent(entities=[anchor]),
        initial_entities=[anchor],
    )

    result = DeterministicQueryCompiler().compile(request)

    assert result.frozen_query_plan is not None
    assert result.frozen_query_plan.arguments["anchors"] == [
        {
            "entity_type": "IP",
            "canonical_value": "203.0.113.77",
            "source_ref": "observation:dynamic",
        }
    ]
    assert result.frozen_query_plan.intent_ref == UUID(
        "00000000-0000-4000-8000-000000000004"
    )
