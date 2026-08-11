"""Over-budget compilation yields typed refinement and creates no Action."""

from datetime import UTC, datetime, timedelta
from uuid import uuid4

from invst.application.orchestration import (
    BudgetView,
    DeclarativeQueryRecipe,
    InProcessIntentCompilerClient,
    IntentPlanningService,
    ReferenceIntentCompiler,
)
from invst.contracts.compiler import IntentCompilerRequest, IntentRefinementFeedback


class RecordingRepository:
    def __init__(self) -> None:
        self.plans: list[object] = []

    def plan_query(self, activation_id, query_plan):
        self.plans.append((activation_id, query_plan))


def request() -> IntentCompilerRequest:
    now = datetime(2026, 8, 11, 12, tzinfo=UTC)
    return IntentCompilerRequest.model_validate(
        {
            "case_id": uuid4(),
            "round_id": uuid4(),
            "intent_ref": uuid4(),
            "intent": {
                "client_ref": "intent:1",
                "gap_ref": uuid4(),
                "target_entities": [
                    {"entity_type": "HOST", "canonical_value": "host-a", "source_ref": "alert:1"}
                ],
                "relation_or_activity": "network_connection",
                "time_semantics": {"start": now, "end": now + timedelta(hours=1)},
                "expected_evidence_types": ["network_event"],
                "reason": "trace path",
                "priority": 1,
                "narrowing_claim": {"narrowed_dimensions": [], "unchanged_dimensions": []},
            },
            "parent_intent_and_feedback": {},
            "asset_ref": {"mode": "APPROVED", "version_or_digest": "asset-v1"},
            "capability_snapshot_ref": uuid4(),
            "connection_constraint_ref": "connection:readonly",
            "budget_view_ref": "budget:tiny",
        }
    )


def test_over_budget_returns_refinement_without_action() -> None:
    recipe = DeclarativeQueryRecipe(
        relation_or_activity="network_connection",
        capability_ref="security.read-events",
        schema_fingerprint="f" * 64,
        declaration_ref="capability:readonly",
        result_schema_ref="schema:events-v1",
        fixed_arguments={"tenant": "test"},
        max_results=100,
    )
    compiler = ReferenceIntentCompiler(
        {recipe.relation_or_activity: recipe},
        lambda _ref: BudgetView(1, 5, 100_000, 10),
    )
    repository = RecordingRepository()
    service = IntentPlanningService(InProcessIntentCompilerClient(compiler), repository)  # type: ignore[arg-type]

    response = service.plan(uuid4(), request())

    assert isinstance(response.root, IntentRefinementFeedback)
    assert response.root.feedback.code == "BUDGET_ROWS"
    assert repository.plans == []
