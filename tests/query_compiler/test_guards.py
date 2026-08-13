from datetime import timedelta

import pytest

from invst.application.query_compiler import (
    DeterministicQueryCompiler,
    QueryBudgetSnapshot,
)
from invst.contracts.autonomy import IntentCompilationKind
from invst.contracts.skills.planning import EntityType

from .conftest import NOW, SOURCE_A, SOURCE_B, capability, intent, target


def assert_refinement(result, code: str, dimension: str) -> None:
    assert result.kind is IntentCompilationKind.REFINE
    assert result.frozen_query_plan is None
    assert result.refinement_feedback is not None
    assert result.refinement_feedback.feedback.code == code
    assert result.refinement_feedback.feedback.violations[0].dimension == dimension


def test_time_window_outside_alert_scope_is_rejected(make_request) -> None:
    request = make_request(
        investigation_intent=intent(
            start=NOW - timedelta(hours=2),
            end=NOW + timedelta(minutes=1),
        )
    )

    result = DeterministicQueryCompiler().compile(request)

    assert_refinement(result, "TIME_WINDOW", "TIME")


def test_unanchored_entity_is_rejected(make_request) -> None:
    foreign = target(EntityType.ACCOUNT, "unanchored-account", "unknown:1")
    request = make_request(investigation_intent=intent(entities=[foreign]))

    result = DeterministicQueryCompiler().compile(request)

    assert_refinement(result, "PERMISSION", "ENTITIES")


def test_additional_case_anchor_is_allowed(make_request) -> None:
    discovered = target(EntityType.FILE, "artifact-77", "receipt:22")
    request = make_request(
        investigation_intent=intent(entities=[discovered]),
        additional_anchors=[discovered],
    )

    result = DeterministicQueryCompiler().compile(request)

    assert result.kind is IntentCompilationKind.COMPILED


def test_data_source_must_be_in_alert_and_connection_intersection(make_request) -> None:
    request = make_request(
        capabilities=[capability(data_source_ref=SOURCE_B)],
        allowed_sources=[SOURCE_A, SOURCE_B],
        connection_sources=[SOURCE_A],
    )

    result = DeterministicQueryCompiler().compile(request)

    assert_refinement(result, "PERMISSION", "CAPABILITY")


def test_metadata_selected_fields_must_stay_in_authorized_scope(make_request) -> None:
    request = make_request(connection_fields=["event.time"])

    result = DeterministicQueryCompiler().compile(request)

    assert_refinement(result, "PERMISSION", "FIELDS")


def test_capability_retention_bound_is_enforced(make_request) -> None:
    retained = capability(available_start=NOW + timedelta(minutes=1))

    result = DeterministicQueryCompiler().compile(
        make_request(capabilities=[retained])
    )

    assert_refinement(result, "RETENTION", "TIME")


@pytest.mark.parametrize(
    "request_kwargs",
    [
        {"capabilities": [capability(read_only=False, declaration_ref=None)]},
        {"connection_read_only": False},
    ],
)
def test_readonly_must_be_provable(make_request, request_kwargs) -> None:
    result = DeterministicQueryCompiler().compile(make_request(**request_kwargs))

    assert_refinement(result, "PERMISSION", "CAPABILITY")


@pytest.mark.parametrize(
    "budget,code,resource",
    [
        (QueryBudgetSnapshot(
            budget_view_ref="budget:calls",
            calls_remaining=0,
            rows_remaining=100,
            bytes_remaining=100_000,
            cost_units_remaining=100,
        ), "BUDGET_CALLS", "calls"),
        (QueryBudgetSnapshot(
            budget_view_ref="budget:rows",
            calls_remaining=100,
            rows_remaining=1,
            bytes_remaining=100_000,
            cost_units_remaining=100,
        ), "BUDGET_ROWS", "rows"),
        (QueryBudgetSnapshot(
            budget_view_ref="budget:bytes",
            calls_remaining=100,
            rows_remaining=100,
            bytes_remaining=1,
            cost_units_remaining=100,
        ), "BUDGET_ROWS", "bytes"),
        (QueryBudgetSnapshot(
            budget_view_ref="budget:cost",
            calls_remaining=100,
            rows_remaining=100,
            bytes_remaining=100_000,
            cost_units_remaining=0,
        ), "BUDGET_COST", "cost_units"),
    ],
)
def test_over_budget_intent_returns_feedback_and_no_plan(
    make_request,
    budget: QueryBudgetSnapshot,
    code: str,
    resource: str,
) -> None:
    result = DeterministicQueryCompiler().compile(make_request(budget=budget))

    assert_refinement(result, code, "RESULT_SCALE")
    assert result.refinement_feedback is not None
    violation = result.refinement_feedback.feedback.violations[0]
    assert violation.requested["resource"] == resource


def test_capability_result_bound_returns_refinement(make_request) -> None:
    narrow_capability = capability(max_results=1, rows_per_hour=100)

    result = DeterministicQueryCompiler().compile(
        make_request(capabilities=[narrow_capability])
    )

    assert_refinement(result, "BUDGET_ROWS", "RESULT_SCALE")
