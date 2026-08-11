"""Deterministic four-dimensional Intent narrowing proof."""

from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum

from invst.contracts.skills.planning import InvestigationIntent


class IntentDimension(StrEnum):
    TIME = "TIME"
    ENTITIES = "ENTITIES"
    FIELDS = "FIELDS"
    RESULT_SCALE = "RESULT_SCALE"


@dataclass(frozen=True, slots=True)
class IntentComparison:
    monotonic: bool
    narrowed: frozenset[IntentDimension]
    widened: frozenset[IntentDimension]


def compare_intents(
    parent: InvestigationIntent,
    child: InvestigationIntent,
    *,
    parent_max_results: int,
    child_max_results: int,
) -> IntentComparison:
    narrowed: set[IntentDimension] = set()
    widened: set[IntentDimension] = set()
    parent_start = datetime.fromisoformat(str(parent.time_semantics.start))
    parent_end = datetime.fromisoformat(str(parent.time_semantics.end))
    child_start = datetime.fromisoformat(str(child.time_semantics.start))
    child_end = datetime.fromisoformat(str(child.time_semantics.end))
    if child_start < parent_start or child_end > parent_end:
        widened.add(IntentDimension.TIME)
    elif child_start > parent_start or child_end < parent_end:
        narrowed.add(IntentDimension.TIME)

    parent_entities = {
        (entity.entity_type.value, entity.canonical_value) for entity in parent.target_entities
    }
    child_entities = {
        (entity.entity_type.value, entity.canonical_value) for entity in child.target_entities
    }
    if not child_entities.issubset(parent_entities):
        widened.add(IntentDimension.ENTITIES)
    elif child_entities != parent_entities:
        narrowed.add(IntentDimension.ENTITIES)

    parent_fields = set(parent.expected_evidence_types)
    child_fields = set(child.expected_evidence_types)
    if not child_fields.issubset(parent_fields):
        widened.add(IntentDimension.FIELDS)
    elif child_fields != parent_fields:
        narrowed.add(IntentDimension.FIELDS)

    if child_max_results > parent_max_results:
        widened.add(IntentDimension.RESULT_SCALE)
    elif child_max_results < parent_max_results:
        narrowed.add(IntentDimension.RESULT_SCALE)
    return IntentComparison(not widened and bool(narrowed), frozenset(narrowed), frozenset(widened))

