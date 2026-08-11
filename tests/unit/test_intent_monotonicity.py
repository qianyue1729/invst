"""Four-dimensional refinement proofs are deterministic and fail closed."""

from datetime import UTC, datetime, timedelta
from uuid import uuid4

from invst.contracts.skills.planning import InvestigationIntent
from invst.domain.query.monotonicity import IntentDimension, compare_intents

NOW = datetime(2026, 8, 11, 12, tzinfo=UTC)


def intent(*, entities: list[str], fields: list[str], start_minutes: int, end_minutes: int):
    return InvestigationIntent.model_validate(
        {
            "client_ref": "intent:test",
            "gap_ref": uuid4(),
            "target_entities": [
                {"entity_type": "HOST", "canonical_value": value, "source_ref": "alert:1"}
                for value in entities
            ],
            "relation_or_activity": "network_connection",
            "time_semantics": {
                "start": NOW + timedelta(minutes=start_minutes),
                "end": NOW + timedelta(minutes=end_minutes),
            },
            "expected_evidence_types": fields,
            "reason": "test convergence",
            "priority": 1,
            "narrowing_claim": {"narrowed_dimensions": [], "unchanged_dimensions": []},
        }
    )


def test_all_four_dimensions_can_narrow_monotonically() -> None:
    parent = intent(
        entities=["host-a", "host-b"],
        fields=["network", "auth"],
        start_minutes=0,
        end_minutes=60,
    )
    child = intent(
        entities=["host-a"], fields=["network"], start_minutes=5, end_minutes=30
    )

    comparison = compare_intents(parent, child, parent_max_results=100, child_max_results=20)

    assert comparison.monotonic
    assert comparison.narrowed == frozenset(IntentDimension)
    assert not comparison.widened


def test_unchanged_intent_is_not_a_refinement() -> None:
    same = intent(entities=["host-a"], fields=["network"], start_minutes=0, end_minutes=60)
    assert not compare_intents(same, same, parent_max_results=10, child_max_results=10).monotonic


def test_widening_any_dimension_fails_closed() -> None:
    parent = intent(entities=["host-a"], fields=["network"], start_minutes=0, end_minutes=60)
    child = intent(
        entities=["host-a", "host-b"],
        fields=["network", "auth"],
        start_minutes=-1,
        end_minutes=61,
    )
    comparison = compare_intents(parent, child, parent_max_results=10, child_max_results=11)

    assert not comparison.monotonic
    assert comparison.widened == frozenset(IntentDimension)
