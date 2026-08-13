"""Deterministic platform-neutral Intent to frozen provider plan compiler."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import datetime
from math import ceil
from typing import Any, Literal, cast
from uuid import UUID, uuid5

from invst.contracts.autonomy import (
    FrozenProviderQueryPlan,
    IntentCompilationKind,
    IntentCompilationResult,
    ProviderBaselineStatus,
)
from invst.contracts.compiler import (
    CollectionScope,
    EstimatedUsage,
    ExpectedResultContract,
    IntentRefinement,
    IntentRefinementFeedback,
    ReadOnlyProof,
    RefinementViolation,
)
from invst.contracts.skills.planning import InvestigationIntent, TargetEntity
from invst.domain.query.capability import (
    QueryCapabilityMetadata,
    QueryCompilationRequest,
)
from invst.domain.query.monotonicity import compare_intents

COMPILER_VERSION = "deterministic-query-compiler.v1"
PLAN_NAMESPACE = UUID("c35e6379-91d0-55f1-bbaa-d67923347637")
FEEDBACK_NAMESPACE = UUID("f567c743-bfc9-56d2-a72f-98dc44ee7e1b")

RefinementCode = Literal[
    "BUDGET_CALLS",
    "BUDGET_ROWS",
    "BUDGET_COST",
    "TIME_WINDOW",
    "PERMISSION",
    "RETENTION",
    "CAPABILITY_UNMAPPED",
    "SCHEMA_DRIFT",
    "UNCOMPILABLE",
    "NON_MONOTONIC_REFINEMENT",
]
RefinementDimension = Literal["TIME", "ENTITIES", "FIELDS", "RESULT_SCALE", "CAPABILITY"]
NarrowingDimension = Literal["TIME", "ENTITIES", "FIELDS", "RESULT_SCALE"]


@dataclass(frozen=True, slots=True)
class _Candidate:
    capability: QueryCapabilityMetadata
    fields: tuple[str, ...]
    usage: EstimatedUsage


@dataclass(frozen=True, slots=True)
class _Failure:
    code: RefinementCode
    dimension: RefinementDimension
    requested: dict[str, Any]
    allowed: dict[str, Any]


def _digest(value: Any) -> str:
    encoded = json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        default=str,
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _entity_payload(entity: TargetEntity) -> dict[str, str]:
    return {
        "entity_type": entity.entity_type.value,
        "canonical_value": entity.canonical_value,
        "source_ref": entity.source_ref,
    }


def _entity_key(entity: TargetEntity) -> tuple[str, str, str]:
    return (entity.entity_type.value, entity.canonical_value, entity.source_ref)


def _normalized_intent(intent: InvestigationIntent) -> dict[str, Any]:
    payload = intent.model_dump(mode="json")
    payload["target_entities"] = sorted(
        (_entity_payload(item) for item in intent.target_entities),
        key=lambda item: (
            item["entity_type"],
            item["canonical_value"],
            item["source_ref"],
        ),
    )
    payload["expected_evidence_types"] = sorted(set(intent.expected_evidence_types))
    payload["time_semantics"]["anchor_refs"] = sorted(set(intent.time_semantics.anchor_refs))
    payload["narrowing_claim"]["narrowed_dimensions"] = sorted(
        set(intent.narrowing_claim.narrowed_dimensions)
    )
    payload["narrowing_claim"]["unchanged_dimensions"] = sorted(
        set(intent.narrowing_claim.unchanged_dimensions)
    )
    return payload


def _normalized_capability(capability: QueryCapabilityMetadata) -> dict[str, Any]:
    payload = capability.model_dump(mode="json")
    payload["supported_activities"] = sorted(set(capability.supported_activities))
    payload["supported_entity_types"] = sorted(
        {item.value for item in capability.supported_entity_types}
    )
    payload["evidence_field_mappings"] = sorted(
        (
            {
                "evidence_type": item.evidence_type,
                "provider_fields": sorted(set(item.provider_fields)),
            }
            for item in capability.evidence_field_mappings
        ),
        key=lambda item: item["evidence_type"],
    )
    payload["record_paths"] = sorted(set(capability.record_paths))
    return payload


def _normalized_request(request: QueryCompilationRequest) -> dict[str, Any]:
    baseline = request.provider_baseline.model_dump(mode="json")
    baseline["query_capability_refs"] = sorted(set(baseline["query_capability_refs"]))
    baseline["provenance_refs"] = sorted(set(baseline["provenance_refs"]))

    descriptor = request.alert_descriptor.model_dump(mode="json")
    descriptor["initial_entities"] = sorted(
        (_entity_payload(item) for item in request.alert_descriptor.initial_entities),
        key=lambda item: (
            item["entity_type"],
            item["canonical_value"],
            item["source_ref"],
        ),
    )
    descriptor["allowed_data_source_refs"] = sorted(
        str(item) for item in request.alert_descriptor.allowed_data_source_refs
    )
    descriptor["allowed_capability_refs"] = sorted(
        set(request.alert_descriptor.allowed_capability_refs)
    )
    descriptor["allowed_fields"] = sorted(set(request.alert_descriptor.allowed_fields))
    descriptor["known_coverage_limits"] = sorted(
        set(request.alert_descriptor.known_coverage_limits)
    )

    constraints = request.connection_constraints.model_dump(mode="json")
    constraints["authorized_data_source_refs"] = sorted(
        str(item) for item in request.connection_constraints.authorized_data_source_refs
    )
    constraints["authorized_capability_refs"] = sorted(
        set(request.connection_constraints.authorized_capability_refs)
    )
    constraints["authorized_fields"] = sorted(
        set(request.connection_constraints.authorized_fields)
    )
    constraints["additional_entity_anchors"] = sorted(
        (
            _entity_payload(item)
            for item in request.connection_constraints.additional_entity_anchors
        ),
        key=lambda item: (
            item["entity_type"],
            item["canonical_value"],
            item["source_ref"],
        ),
    )

    parent: dict[str, Any] | None = None
    if request.parent is not None:
        parent = request.parent.model_dump(mode="json")
        parent["intent"] = _normalized_intent(request.parent.intent)

    return {
        "contract_version": request.contract_version,
        "intent_ref": str(request.intent_ref),
        "intent": _normalized_intent(request.intent),
        "provider_baseline": baseline,
        "alert_descriptor": descriptor,
        "asset_ref": request.asset_ref.model_dump(mode="json"),
        "capability_snapshot_ref": str(request.capability_snapshot_ref),
        "capabilities": sorted(
            (_normalized_capability(item) for item in request.capabilities),
            key=lambda item: (
                item["capability_ref"],
                item["data_source_ref"],
                _digest(item),
            ),
        ),
        "connection_constraints": constraints,
        "budget": request.budget.model_dump(mode="json"),
        "parent": parent,
        "attempt_index": request.attempt_index,
    }


def _scope_digest(request: QueryCompilationRequest) -> str:
    constraints = request.connection_constraints
    anchors = [
        *request.alert_descriptor.initial_entities,
        *constraints.additional_entity_anchors,
    ]
    return _digest(
        {
            "provider_baseline_ref": request.provider_baseline.provider_baseline_ref,
            "alert_ref": request.alert_descriptor.alert_ref,
            "alert_descriptor_digest": request.alert_descriptor.descriptor_digest,
            "scope_semantics_version": request.provider_baseline.scope_semantics_version,
            "alert_time_range": request.alert_descriptor.allowed_time_range.model_dump(mode="json"),
            "connection_time_range": (
                constraints.allowed_time_range.model_dump(mode="json")
                if constraints.allowed_time_range is not None
                else None
            ),
            "data_source_refs": sorted(
                str(item) for item in request.alert_descriptor.allowed_data_source_refs
            ),
            "connection_data_source_refs": sorted(
                str(item) for item in constraints.authorized_data_source_refs
            ),
            "capability_refs": sorted(request.alert_descriptor.allowed_capability_refs),
            "connection_capability_refs": sorted(constraints.authorized_capability_refs),
            "allowed_fields": sorted(request.alert_descriptor.allowed_fields),
            "connection_fields": sorted(constraints.authorized_fields),
            "entity_anchors": sorted(_entity_key(item) for item in anchors),
            "connection_constraint_ref": constraints.connection_constraint_ref,
            "read_only": constraints.read_only,
        }
    )


def _schema_fingerprint(capability: QueryCapabilityMetadata) -> str:
    return _digest(
        {
            "input_schema": capability.input_schema,
            "output_schema": capability.output_schema,
        }
    )


def _contains_time(
    start: datetime,
    end: datetime,
    allowed_start: datetime,
    allowed_end: datetime,
) -> bool:
    return start >= allowed_start and end <= allowed_end


def _estimate_usage(
    intent: InvestigationIntent,
    capability: QueryCapabilityMetadata,
) -> EstimatedUsage:
    duration_seconds = max(
        1,
        ceil((intent.time_semantics.end - intent.time_semantics.start).total_seconds()),
    )
    entity_count = len({_entity_key(item) for item in intent.target_entities})
    rows = max(
        1,
        ceil(
            entity_count
            * duration_seconds
            * capability.estimated_rows_per_entity_hour
            / 3600
        ),
    )
    calls = ceil(rows / capability.max_rows_per_call)
    return EstimatedUsage(
        calls=calls,
        rows=rows,
        bytes=rows * capability.bytes_per_row,
        cost_units=calls * capability.cost_units_per_call,
    )


def _budget_failure(request: QueryCompilationRequest, usage: EstimatedUsage) -> _Failure | None:
    budget = request.budget
    checks: tuple[tuple[RefinementCode, int, int, str], ...] = (
        ("BUDGET_CALLS", usage.calls, budget.calls_remaining, "calls"),
        ("BUDGET_ROWS", usage.rows, budget.rows_remaining, "rows"),
        ("BUDGET_ROWS", usage.bytes, budget.bytes_remaining, "bytes"),
        ("BUDGET_COST", usage.cost_units, budget.cost_units_remaining, "cost_units"),
    )
    for code, requested, allowed, resource in checks:
        if requested > allowed:
            return _Failure(
                code,
                "RESULT_SCALE",
                {"resource": resource, "amount": requested},
                {"resource": resource, "amount": allowed},
            )
    return None


def _properties_declared(capability: QueryCapabilityMetadata) -> bool:
    """Fail closed when bindings disagree with a pinned top-level JSON Schema."""

    properties = capability.input_schema.get("properties")
    if capability.input_schema.get("type") != "object" or not isinstance(properties, dict):
        return False
    bindings = capability.argument_bindings
    generated = {
        bindings.data_source,
        bindings.entities,
        bindings.start,
        bindings.end,
        bindings.fields,
        bindings.max_results,
        *capability.fixed_arguments,
    }
    if not generated.issubset(properties):
        return False
    required = capability.input_schema.get("required", [])
    return isinstance(required, list) and all(
        isinstance(item, str) and item in generated for item in required
    )


def _parent_comparison_digest(
    request: QueryCompilationRequest,
    *,
    child_max_results: int | None = None,
) -> str:
    parent = request.parent
    return _digest(
        {
            "parent_intent_ref": str(parent.intent_ref) if parent is not None else None,
            "parent": _normalized_intent(parent.intent) if parent is not None else None,
            "parent_max_results": parent.max_results if parent is not None else None,
            "child": _normalized_intent(request.intent),
            "child_max_results": child_max_results,
        }
    )


class DeterministicQueryCompiler:
    """Compile solely from pinned metadata and immutable authorization inputs."""

    def __init__(self, compiler_version: str = COMPILER_VERSION) -> None:
        if not compiler_version.strip():
            raise ValueError("compiler_version must be non-empty")
        self.compiler_version = compiler_version

    def compile(self, request: QueryCompilationRequest) -> IntentCompilationResult:
        # Revalidation preserves the closed-world boundary even if a caller uses
        # model_construct or passes a deserialized mapping through a loose adapter.
        request = QueryCompilationRequest.model_validate(request)
        input_digest = _digest(_normalized_request(request))

        parent_failure = self._validate_parent_before_scope(request)
        if parent_failure is not None:
            return self._refinement(request, input_digest, parent_failure)

        scope_failure = self._validate_scope(request)
        if scope_failure is not None:
            return self._refinement(request, input_digest, scope_failure)

        candidates, failures = self._candidates(request)
        if not candidates:
            failure = self._preferred_failure(failures)
            return self._refinement(request, input_digest, failure)

        candidates = sorted(candidates, key=self._candidate_key)
        selected = next(
            (item for item in candidates if _budget_failure(request, item.usage) is None),
            candidates[0],
        )

        parent_failure = self._validate_parent_result_scale(request, selected.usage.rows)
        if parent_failure is not None:
            return self._refinement(request, input_digest, parent_failure)

        budget_failure = _budget_failure(request, selected.usage)
        if budget_failure is not None:
            return self._refinement(request, input_digest, budget_failure)

        return self._compiled(request, input_digest, selected)

    @staticmethod
    def _validate_parent_before_scope(request: QueryCompilationRequest) -> _Failure | None:
        parent = request.parent
        declared_parent = request.intent.narrowing_parent_intent_ref
        if parent is None:
            if declared_parent is not None:
                return _Failure(
                    "UNCOMPILABLE",
                    "CAPABILITY",
                    {"parent_intent_ref": str(declared_parent)},
                    {"parent_context": "required"},
                )
            return None
        if declared_parent != parent.intent_ref:
            return _Failure(
                "NON_MONOTONIC_REFINEMENT",
                "ENTITIES",
                {"parent_intent_ref": str(declared_parent)},
                {"parent_intent_ref": str(parent.intent_ref)},
            )
        if request.intent.gap_ref != parent.intent.gap_ref:
            return _Failure(
                "NON_MONOTONIC_REFINEMENT",
                "CAPABILITY",
                {"gap_ref": str(request.intent.gap_ref)},
                {"gap_ref": str(parent.intent.gap_ref)},
            )
        if request.intent.relation_or_activity != parent.intent.relation_or_activity:
            return _Failure(
                "NON_MONOTONIC_REFINEMENT",
                "CAPABILITY",
                {"relation_or_activity": request.intent.relation_or_activity},
                {"relation_or_activity": parent.intent.relation_or_activity},
            )
        comparison = compare_intents(
            parent.intent,
            request.intent,
            parent_max_results=parent.max_results,
            child_max_results=parent.max_results,
        )
        if comparison.widened:
            dimension = cast(
                RefinementDimension,
                sorted(item.value for item in comparison.widened)[0],
            )
            return _Failure(
                "NON_MONOTONIC_REFINEMENT",
                dimension,
                {"widened_dimensions": sorted(item.value for item in comparison.widened)},
                {"must_not_widen": ["TIME", "ENTITIES", "FIELDS", "RESULT_SCALE"]},
            )
        return None

    @staticmethod
    def _validate_parent_result_scale(
        request: QueryCompilationRequest,
        child_max_results: int,
    ) -> _Failure | None:
        parent = request.parent
        if parent is None:
            return None
        comparison = compare_intents(
            parent.intent,
            request.intent,
            parent_max_results=parent.max_results,
            child_max_results=child_max_results,
        )
        if comparison.monotonic:
            return None
        return _Failure(
            "NON_MONOTONIC_REFINEMENT",
            "RESULT_SCALE",
            {
                "max_results": child_max_results,
                "widened_dimensions": sorted(item.value for item in comparison.widened),
            },
            {
                "parent_max_results": parent.max_results,
                "requires_strict_narrowing": True,
            },
        )

    @staticmethod
    def _validate_scope(request: QueryCompilationRequest) -> _Failure | None:
        baseline = request.provider_baseline
        descriptor = request.alert_descriptor
        constraints = request.connection_constraints
        intent = request.intent

        if baseline.status is not ProviderBaselineStatus.DEPLOYED:
            return _Failure(
                "PERMISSION",
                "CAPABILITY",
                {"baseline_status": baseline.status.value},
                {"baseline_status": ProviderBaselineStatus.DEPLOYED.value},
            )
        if descriptor.provider_baseline_ref != baseline.provider_baseline_ref:
            return _Failure(
                "SCHEMA_DRIFT",
                "CAPABILITY",
                {"provider_baseline_ref": descriptor.provider_baseline_ref},
                {"provider_baseline_ref": baseline.provider_baseline_ref},
            )
        if request.capability_snapshot_ref != baseline.capability_snapshot_ref:
            return _Failure(
                "SCHEMA_DRIFT",
                "CAPABILITY",
                {"capability_snapshot_ref": str(request.capability_snapshot_ref)},
                {"capability_snapshot_ref": str(baseline.capability_snapshot_ref)},
            )
        capability_refs = [item.capability_ref for item in request.capabilities]
        if len(set(capability_refs)) != len(capability_refs):
            return _Failure(
                "SCHEMA_DRIFT",
                "CAPABILITY",
                {"capability_refs": sorted(capability_refs)},
                {"unique_capability_refs": True},
            )
        if not constraints.read_only:
            return _Failure(
                "PERMISSION",
                "CAPABILITY",
                {"read_only": False},
                {"read_only": True},
            )

        allowed_time = descriptor.allowed_time_range
        if not _contains_time(
            intent.time_semantics.start,
            intent.time_semantics.end,
            allowed_time.start,
            allowed_time.end,
        ):
            return _Failure(
                "TIME_WINDOW",
                "TIME",
                intent.time_semantics.model_dump(mode="json"),
                allowed_time.model_dump(mode="json"),
            )
        if constraints.allowed_time_range is not None and not _contains_time(
            intent.time_semantics.start,
            intent.time_semantics.end,
            constraints.allowed_time_range.start,
            constraints.allowed_time_range.end,
        ):
            return _Failure(
                "PERMISSION",
                "TIME",
                intent.time_semantics.model_dump(mode="json"),
                constraints.allowed_time_range.model_dump(mode="json"),
            )

        anchors = {
            _entity_key(item)
            for item in (
                *descriptor.initial_entities,
                *constraints.additional_entity_anchors,
            )
        }
        requested = {_entity_key(item) for item in intent.target_entities}
        if not requested.issubset(anchors):
            return _Failure(
                "PERMISSION",
                "ENTITIES",
                {"entities": [list(item) for item in sorted(requested)]},
                {"anchored_entities": [list(item) for item in sorted(anchors)]},
            )
        return None

    @staticmethod
    def _candidates(
        request: QueryCompilationRequest,
    ) -> tuple[list[_Candidate], list[_Failure]]:
        descriptor = request.alert_descriptor
        constraints = request.connection_constraints
        baseline = request.provider_baseline
        intent = request.intent
        failures: list[_Failure] = []
        candidates: list[_Candidate] = []

        data_sources = set(descriptor.allowed_data_source_refs)
        if constraints.authorized_data_source_refs:
            data_sources.intersection_update(constraints.authorized_data_source_refs)
        capability_refs = set(descriptor.allowed_capability_refs).intersection(
            baseline.query_capability_refs
        )
        if constraints.authorized_capability_refs:
            capability_refs.intersection_update(constraints.authorized_capability_refs)

        if not data_sources or not capability_refs:
            return [], [
                _Failure(
                    "PERMISSION",
                    "CAPABILITY",
                    {
                        "data_source_count": len(data_sources),
                        "capability_count": len(capability_refs),
                    },
                    {"authorized_scope_required": True},
                )
            ]

        requested_activity = intent.relation_or_activity.casefold()
        requested_entity_types = {item.entity_type for item in intent.target_entities}
        requested_evidence = set(intent.expected_evidence_types)
        duration_seconds = ceil(
            (intent.time_semantics.end - intent.time_semantics.start).total_seconds()
        )
        descriptor_fields = set(descriptor.allowed_fields)
        connection_fields = set(constraints.authorized_fields)

        for capability in request.capabilities:
            if capability.capability_snapshot_ref != request.capability_snapshot_ref:
                failures.append(
                    _Failure(
                        "SCHEMA_DRIFT",
                        "CAPABILITY",
                        {"capability_ref": capability.capability_ref},
                        {"capability_snapshot_ref": str(request.capability_snapshot_ref)},
                    )
                )
                continue
            if (
                capability.capability_ref not in capability_refs
                or capability.data_source_ref not in data_sources
            ):
                failures.append(
                    _Failure(
                        "PERMISSION",
                        "CAPABILITY",
                        {
                            "capability_ref": capability.capability_ref,
                            "data_source_ref": str(capability.data_source_ref),
                        },
                        {"within_authorized_scope": True},
                    )
                )
                continue
            if not capability.read_only or capability.read_only_declaration_ref is None:
                failures.append(
                    _Failure(
                        "PERMISSION",
                        "CAPABILITY",
                        {"capability_ref": capability.capability_ref, "read_only": False},
                        {"verified_read_only_declaration": True},
                    )
                )
                continue
            if not _properties_declared(capability):
                failures.append(
                    _Failure(
                        "SCHEMA_DRIFT",
                        "CAPABILITY",
                        {"capability_ref": capability.capability_ref},
                        {"bindings_declared_by_input_schema": True},
                    )
                )
                continue
            if requested_activity not in {
                item.casefold() for item in capability.supported_activities
            } or not requested_entity_types.issubset(capability.supported_entity_types):
                failures.append(
                    _Failure(
                        "CAPABILITY_UNMAPPED",
                        "CAPABILITY",
                        {
                            "activity": intent.relation_or_activity,
                            "entity_types": sorted(item.value for item in requested_entity_types),
                        },
                        {"capability_ref": capability.capability_ref},
                    )
                )
                continue

            field_mapping = {
                item.evidence_type: item.provider_fields
                for item in capability.evidence_field_mappings
            }
            if not requested_evidence.issubset(field_mapping):
                failures.append(
                    _Failure(
                        "CAPABILITY_UNMAPPED",
                        "FIELDS",
                        {"evidence_types": sorted(requested_evidence)},
                        {"evidence_types": sorted(field_mapping)},
                    )
                )
                continue
            selected_fields = tuple(
                sorted(
                    {
                        field
                        for evidence_type in requested_evidence
                        for field in field_mapping[evidence_type]
                    }
                )
            )
            if descriptor_fields and not set(selected_fields).issubset(descriptor_fields):
                failures.append(
                    _Failure(
                        "PERMISSION",
                        "FIELDS",
                        {"fields": list(selected_fields)},
                        {"fields": sorted(descriptor_fields)},
                    )
                )
                continue
            if connection_fields and not set(selected_fields).issubset(connection_fields):
                failures.append(
                    _Failure(
                        "PERMISSION",
                        "FIELDS",
                        {"fields": list(selected_fields)},
                        {"fields": sorted(connection_fields)},
                    )
                )
                continue
            if capability.available_time_range is not None and not _contains_time(
                intent.time_semantics.start,
                intent.time_semantics.end,
                capability.available_time_range.start,
                capability.available_time_range.end,
            ):
                failures.append(
                    _Failure(
                        "RETENTION",
                        "TIME",
                        intent.time_semantics.model_dump(mode="json"),
                        capability.available_time_range.model_dump(mode="json"),
                    )
                )
                continue
            if duration_seconds > capability.max_window_seconds:
                failures.append(
                    _Failure(
                        "TIME_WINDOW",
                        "TIME",
                        {"seconds": duration_seconds},
                        {"seconds": capability.max_window_seconds},
                    )
                )
                continue
            entity_count = len({_entity_key(item) for item in intent.target_entities})
            if entity_count > capability.max_entities:
                failures.append(
                    _Failure(
                        "UNCOMPILABLE",
                        "ENTITIES",
                        {"count": len(intent.target_entities)},
                        {"count": capability.max_entities},
                    )
                )
                continue

            usage = _estimate_usage(intent, capability)
            if usage.rows > capability.max_results:
                failures.append(
                    _Failure(
                        "BUDGET_ROWS",
                        "RESULT_SCALE",
                        {"amount": usage.rows},
                        {"amount": capability.max_results},
                    )
                )
                continue
            candidates.append(_Candidate(capability, selected_fields, usage))

        return candidates, failures

    @staticmethod
    def _candidate_key(candidate: _Candidate) -> tuple[Any, ...]:
        usage = candidate.usage
        capability = candidate.capability
        return (
            usage.cost_units,
            usage.calls,
            usage.rows,
            usage.bytes,
            len(candidate.fields),
            capability.capability_ref,
            str(capability.data_source_ref),
            _schema_fingerprint(capability),
        )

    @staticmethod
    def _preferred_failure(failures: list[_Failure]) -> _Failure:
        if not failures:
            return _Failure(
                "CAPABILITY_UNMAPPED",
                "CAPABILITY",
                {"capabilities": 0},
                {"matching_capability_required": True},
            )
        priority = {
            "SCHEMA_DRIFT": 0,
            "PERMISSION": 1,
            "RETENTION": 2,
            "TIME_WINDOW": 3,
            "BUDGET_CALLS": 4,
            "BUDGET_ROWS": 4,
            "BUDGET_COST": 4,
            "UNCOMPILABLE": 5,
            "CAPABILITY_UNMAPPED": 6,
            "NON_MONOTONIC_REFINEMENT": 7,
        }
        return sorted(
            failures,
            key=lambda item: (
                priority[item.code],
                item.code,
                item.dimension,
                _digest(item.requested),
            ),
        )[0]

    def _compiled(
        self,
        request: QueryCompilationRequest,
        input_digest: str,
        selected: _Candidate,
    ) -> IntentCompilationResult:
        capability = selected.capability
        scope = CollectionScope(
            entities=sorted(
                {
                    f"{item.entity_type.value}:{item.canonical_value}"
                    for item in request.intent.target_entities
                }
            ),
            start=request.intent.time_semantics.start.isoformat(),
            end=request.intent.time_semantics.end.isoformat(),
            fields=list(selected.fields),
            max_results=selected.usage.rows,
        )
        bindings = capability.argument_bindings
        arguments: dict[str, Any] = dict(capability.fixed_arguments)
        arguments.update(
            {
                bindings.data_source: str(capability.data_source_ref),
                bindings.entities: sorted(
                    (_entity_payload(item) for item in request.intent.target_entities),
                    key=lambda item: (
                        item["entity_type"],
                        item["canonical_value"],
                        item["source_ref"],
                    ),
                ),
                bindings.start: scope.start,
                bindings.end: scope.end,
                bindings.fields: list(selected.fields),
                bindings.max_results: scope.max_results,
            }
        )
        expected_result = ExpectedResultContract(
            record_paths=sorted(set(capability.record_paths)),
            schema_ref=capability.result_schema_ref,
        )
        intent_digest = _digest(_normalized_intent(request.intent))
        authorized_scope_digest = _scope_digest(request)
        schema_fingerprint = _schema_fingerprint(capability)
        plan_payload = {
            "intent_ref": str(request.intent_ref),
            "intent_digest": intent_digest,
            "provider_baseline_ref": request.provider_baseline.provider_baseline_ref,
            "alert_ref": request.alert_descriptor.alert_ref,
            "alert_descriptor_digest": request.alert_descriptor.descriptor_digest,
            "authorized_scope_digest": authorized_scope_digest,
            "asset_ref": request.asset_ref.model_dump(mode="json"),
            "capability_ref": capability.capability_ref,
            "schema_fingerprint": schema_fingerprint,
            "read_only_proof": {
                "declaration_ref": capability.read_only_declaration_ref,
                "verdict": "VERIFIED",
            },
            "arguments": arguments,
            "collection_scope": scope.model_dump(mode="json"),
            "expected_result_contract": expected_result.model_dump(mode="json"),
            "estimated_usage": selected.usage.model_dump(mode="json"),
            "compiler_version": self.compiler_version,
        }
        plan_digest = _digest(plan_payload)
        plan = FrozenProviderQueryPlan(
            plan_id=uuid5(PLAN_NAMESPACE, plan_digest),
            intent_ref=request.intent_ref,
            intent_digest=intent_digest,
            provider_baseline_ref=request.provider_baseline.provider_baseline_ref,
            alert_ref=request.alert_descriptor.alert_ref,
            alert_descriptor_digest=request.alert_descriptor.descriptor_digest,
            authorized_scope_digest=authorized_scope_digest,
            asset_ref=request.asset_ref,
            capability_ref=capability.capability_ref,
            schema_fingerprint=schema_fingerprint,
            read_only_proof=ReadOnlyProof(
                declaration_ref=cast(str, capability.read_only_declaration_ref)
            ),
            arguments=arguments,
            collection_scope=scope,
            expected_result_contract=expected_result,
            estimated_usage=selected.usage,
            compiler_version=self.compiler_version,
            plan_digest=plan_digest,
        )
        result_digest = _digest(
            {
                "kind": IntentCompilationKind.COMPILED.value,
                "input_digest": input_digest,
                "plan_digest": plan_digest,
            }
        )
        return IntentCompilationResult(
            kind=IntentCompilationKind.COMPILED,
            intent_ref=request.intent_ref,
            compiler_version=self.compiler_version,
            input_digest=input_digest,
            result_digest=result_digest,
            frozen_query_plan=plan,
        )

    def _refinement(
        self,
        request: QueryCompilationRequest,
        input_digest: str,
        failure: _Failure,
    ) -> IntentCompilationResult:
        comparison_digest = _parent_comparison_digest(request)
        feedback_seed = _digest(
            {
                "input_digest": input_digest,
                "code": failure.code,
                "dimension": failure.dimension,
                "requested": failure.requested,
                "allowed": failure.allowed,
            }
        )
        required_narrowing: list[NarrowingDimension] = []
        if failure.dimension != "CAPABILITY":
            required_narrowing = [cast(NarrowingDimension, failure.dimension)]
        feedback = IntentRefinementFeedback(
            feedback=IntentRefinement(
                feedback_id=uuid5(FEEDBACK_NAMESPACE, feedback_seed),
                intent_ref=request.intent_ref,
                code=failure.code,
                violations=[
                    RefinementViolation(
                        dimension=failure.dimension,
                        requested=failure.requested,
                        allowed=failure.allowed,
                    )
                ],
                required_narrowing=required_narrowing,
                must_not_widen=["TIME", "ENTITIES", "FIELDS", "RESULT_SCALE"],
                parent_comparison_digest=comparison_digest,
                attempt_index=request.attempt_index,
            )
        )
        result_digest = _digest(
            {
                "kind": IntentCompilationKind.REFINE.value,
                "input_digest": input_digest,
                "feedback": feedback.model_dump(mode="json"),
            }
        )
        return IntentCompilationResult(
            kind=IntentCompilationKind.REFINE,
            intent_ref=request.intent_ref,
            compiler_version=self.compiler_version,
            input_digest=input_digest,
            result_digest=result_digest,
            refinement_feedback=feedback,
        )


# The shorter name reads naturally at call sites; both names denote the same
# implementation rather than two subtly different compiler variants.
InvestigationIntentCompiler = DeterministicQueryCompiler


def compile_intent(
    request: QueryCompilationRequest,
    *,
    compiler_version: str = COMPILER_VERSION,
) -> IntentCompilationResult:
    """Compile one request without retaining mutable process state."""

    return DeterministicQueryCompiler(compiler_version).compile(request)


__all__ = [
    "COMPILER_VERSION",
    "DeterministicQueryCompiler",
    "InvestigationIntentCompiler",
    "compile_intent",
]
