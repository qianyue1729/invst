from datetime import timedelta
from uuid import UUID

from invst.application.query_compiler import (
    DeterministicQueryCompiler,
    ParentIntentCompilation,
)
from invst.contracts.autonomy import IntentCompilationKind

from .conftest import INTENT_REF, NOW, capability, intent, target

PARENT_REF = UUID("00000000-0000-4000-8000-000000000099")


def test_parent_child_refinement_strictly_converges(make_request) -> None:
    parent_intent = intent(
        entities=[target(value="node-alpha"), target(value="node-beta", source_ref="claim:beta")],
        start=NOW,
        end=NOW + timedelta(minutes=30),
        evidence_types=["activity_event", "identity_event"],
    )
    child_intent = intent(
        entities=[target(value="node-alpha")],
        start=NOW + timedelta(minutes=5),
        end=NOW + timedelta(minutes=15),
        parent_ref=PARENT_REF,
    )
    cap = capability(
        mappings=[
            {
                "evidence_type": "activity_event",
                "provider_fields": ["event.time", "event.kind"],
            },
            {
                "evidence_type": "identity_event",
                "provider_fields": ["actor.id"],
            },
        ]
    )
    parent = ParentIntentCompilation(
        intent_ref=PARENT_REF,
        intent=parent_intent,
        max_results=20,
    )
    request = make_request(
        investigation_intent=child_intent,
        capabilities=[cap],
        initial_entities=parent_intent.target_entities,
        allowed_fields=["event.time", "event.kind", "actor.id"],
        parent=parent,
    )

    result = DeterministicQueryCompiler().compile(request)

    assert result.kind is IntentCompilationKind.COMPILED
    assert result.frozen_query_plan is not None
    assert result.frozen_query_plan.collection_scope.max_results < parent.max_results


def test_wider_child_is_rejected_before_plan_creation(make_request) -> None:
    parent_intent = intent(start=NOW, end=NOW + timedelta(minutes=15))
    wider_child = intent(
        start=NOW - timedelta(minutes=1),
        end=NOW + timedelta(minutes=16),
        parent_ref=PARENT_REF,
    )
    parent = ParentIntentCompilation(
        intent_ref=PARENT_REF,
        intent=parent_intent,
        max_results=10,
    )

    result = DeterministicQueryCompiler().compile(
        make_request(investigation_intent=wider_child, parent=parent)
    )

    assert result.kind is IntentCompilationKind.REFINE
    assert result.frozen_query_plan is None
    assert result.refinement_feedback is not None
    assert result.refinement_feedback.feedback.code == "NON_MONOTONIC_REFINEMENT"
    assert result.refinement_feedback.feedback.violations[0].dimension == "TIME"


def test_unchanged_child_is_not_a_refinement(make_request) -> None:
    parent_intent = intent()
    same_child = intent(parent_ref=PARENT_REF)
    parent = ParentIntentCompilation(
        intent_ref=PARENT_REF,
        intent=parent_intent,
        max_results=3,
    )

    result = DeterministicQueryCompiler().compile(
        make_request(investigation_intent=same_child, parent=parent)
    )

    assert result.kind is IntentCompilationKind.REFINE
    assert result.refinement_feedback is not None
    assert result.refinement_feedback.feedback.code == "NON_MONOTONIC_REFINEMENT"


def test_duplicate_query_has_stable_ids_and_digests(make_request) -> None:
    compiler = DeterministicQueryCompiler()
    request = make_request()

    first = compiler.compile(request)
    second = compiler.compile(request)

    assert first == second
    assert first.input_digest == second.input_digest
    assert first.result_digest == second.result_digest
    assert first.frozen_query_plan is not None
    assert second.frozen_query_plan is not None
    assert first.frozen_query_plan.plan_id == second.frozen_query_plan.plan_id
    assert first.frozen_query_plan.plan_digest == second.frozen_query_plan.plan_digest
    assert first.frozen_query_plan.authorized_scope_digest == (
        second.frozen_query_plan.authorized_scope_digest
    )


def test_semantically_unordered_metadata_has_same_compilation(make_request) -> None:
    primary = capability()
    secondary = capability(
        capability_ref="capability:secondary:read",
        cost_units_per_call=2,
    )
    allowed_capabilities = [primary.capability_ref, secondary.capability_ref]
    first = make_request(
        capabilities=[primary, secondary],
        allowed_capabilities=allowed_capabilities,
    )
    second = make_request(
        capabilities=[secondary, primary],
        allowed_capabilities=list(reversed(allowed_capabilities)),
    )

    first_result = DeterministicQueryCompiler().compile(first)
    second_result = DeterministicQueryCompiler().compile(second)

    assert first_result.input_digest == second_result.input_digest
    assert first_result.result_digest == second_result.result_digest
    assert first_result.frozen_query_plan == second_result.frozen_query_plan
    assert first_result.intent_ref == INTENT_REF


def test_schema_fingerprint_changes_only_with_schema_content(make_request) -> None:
    first = DeterministicQueryCompiler().compile(
        make_request(capabilities=[capability(schema_suffix="one")])
    )
    second = DeterministicQueryCompiler().compile(
        make_request(capabilities=[capability(schema_suffix="two")])
    )

    assert first.frozen_query_plan is not None
    assert second.frozen_query_plan is not None
    assert first.frozen_query_plan.schema_fingerprint != (
        second.frozen_query_plan.schema_fingerprint
    )
