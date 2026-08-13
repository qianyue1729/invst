"""Shared provider-backed autonomous-investigation contracts.

These contracts intentionally stop at service boundaries.  They define the data
that later Provider, runtime, and persistence slices may exchange without
implementing any of those business paths here.
"""

from collections.abc import Mapping, Sequence
from datetime import datetime
from enum import StrEnum
from typing import Literal
from uuid import UUID

from pydantic import Field, JsonValue, field_validator, model_validator

from invst.contracts.base import (
    BoundedStr,
    ContractModel,
    NonEmptyStr,
    OpaqueRef,
    Sha256,
    TimeRange,
)
from invst.contracts.compiler import (
    CollectionScope,
    CompilerAssetRef,
    EstimatedUsage,
    ExpectedResultContract,
    IntentRefinementFeedback,
    ReadOnlyProof,
)
from invst.contracts.enums import LifecycleStatus, SopPhase
from invst.contracts.skills.planning import InvestigationIntent, TargetEntity

_FORBIDDEN_PROVIDER_HINT_KEYS = frozenset(
    {
        "curated_frontier",
        "curated_frontiers",
        "dataset_round",
        "evidence_frontier",
        "evidence_frontiers",
        "evidence_round",
        "evidence_rounds",
        "expected_observation_ref",
        "expected_observation_refs",
        "expected_path",
        "fallback_query",
        "ground_truth",
        "hidden_path",
        "hidden_paths",
        "hidden_truth",
        "observation_ref",
        "observation_refs",
        "offline_fallback",
        "precompiled_plan",
        "precompiled_query",
        "precomputed_query",
        "query_template",
        "query_templates",
    }
)
_FORBIDDEN_PROVIDER_HINT_KEYS_COMPACT = frozenset(
    key.replace("_", "") for key in _FORBIDDEN_PROVIDER_HINT_KEYS
)


def _normalized_key(value: object) -> str:
    return "".join(character.lower() for character in str(value) if character.isalnum())


def _reject_prearranged_provider_hints(value: JsonValue, *, path: str) -> JsonValue:
    """Reject runtime-visible benchmark hints, even when nested in JSON payloads."""

    if isinstance(value, Mapping):
        for key, child in value.items():
            if _normalized_key(key) in _FORBIDDEN_PROVIDER_HINT_KEYS_COMPACT:
                raise ValueError(
                    f"provider-backed contract contains forbidden hint key at {path}.{key}"
                )
            _reject_prearranged_provider_hints(child, path=f"{path}.{key}")
    elif isinstance(value, Sequence) and not isinstance(value, (str, bytes, bytearray)):
        for index, child in enumerate(value):
            _reject_prearranged_provider_hints(child, path=f"{path}[{index}]")
    return value


def _reject_forbidden_ref_tokens(values: Sequence[str], *, path: str) -> Sequence[str]:
    for index, value in enumerate(values):
        normalized = _normalized_key(value)
        if any(token in normalized for token in _FORBIDDEN_PROVIDER_HINT_KEYS_COMPACT):
            raise ValueError(
                f"provider-backed contract contains forbidden hint ref at {path}[{index}]"
            )
    return values


class ProviderBaselineStatus(StrEnum):
    DEPLOYED = "DEPLOYED"
    RETIRED = "RETIRED"


class ProviderExternalClaim(ContractModel):
    claim_ref: OpaqueRef
    claim_type: NonEmptyStr
    title: BoundedStr
    summary: BoundedStr
    occurred_at: datetime | None = None
    attributes: dict[str, JsonValue] = Field(default_factory=dict, max_length=100)

    @field_validator("occurred_at")
    @classmethod
    def require_timezone(cls, value: datetime | None) -> datetime | None:
        if value is not None and (value.tzinfo is None or value.utcoffset() is None):
            raise ValueError("claim timestamp must include an RFC3339 timezone")
        return value

    @field_validator("attributes")
    @classmethod
    def reject_hidden_claim_hints(cls, value: dict[str, JsonValue]) -> dict[str, JsonValue]:
        _reject_prearranged_provider_hints(value, path="external_claim.attributes")
        return value


class ProviderBaselineVersion(ContractModel):
    """Runtime-visible immutable Provider baseline; scoring truth is deliberately absent."""

    contract_version: Literal["provider-baseline-version.v1"] = "provider-baseline-version.v1"
    provider_baseline_ref: OpaqueRef
    provider_id: NonEmptyStr
    dataset_id: NonEmptyStr
    dataset_version: NonEmptyStr
    catalog_version: NonEmptyStr
    query_contract_version: NonEmptyStr
    catalog_digest: Sha256
    capability_snapshot_ref: UUID
    query_capability_refs: list[OpaqueRef] = Field(min_length=1, max_length=100)
    scope_semantics_version: NonEmptyStr
    provenance_refs: list[OpaqueRef] = Field(default_factory=list, max_length=100)
    read_only: Literal[True] = True
    status: ProviderBaselineStatus
    content_digest: Sha256

    @field_validator("query_capability_refs", "provenance_refs")
    @classmethod
    def reject_hidden_baseline_refs(cls, value: list[str]) -> list[str]:
        _reject_forbidden_ref_tokens(value, path="provider_baseline.refs")
        return value


class ProviderAlertDescriptor(ContractModel):
    """The only Provider catalog object from which a provider-backed Case may start."""

    contract_version: Literal["provider-alert-descriptor.v1"] = "provider-alert-descriptor.v1"
    provider_baseline_ref: OpaqueRef
    alert_ref: OpaqueRef
    alert_version: NonEmptyStr
    descriptor_digest: Sha256
    source_instance_ref: UUID
    status: NonEmptyStr
    severity: NonEmptyStr
    external_claim: ProviderExternalClaim
    allowed_time_range: TimeRange
    initial_entities: list[TargetEntity] = Field(min_length=1, max_length=100)
    allowed_data_source_refs: list[UUID] = Field(min_length=1, max_length=100)
    allowed_capability_refs: list[OpaqueRef] = Field(min_length=1, max_length=100)
    allowed_fields: list[NonEmptyStr] = Field(default_factory=list, max_length=1000)
    known_coverage_limits: list[BoundedStr] = Field(default_factory=list, max_length=100)

    @field_validator("allowed_capability_refs", "allowed_fields")
    @classmethod
    def reject_prearranged_scope_refs(cls, value: list[str]) -> list[str]:
        _reject_forbidden_ref_tokens(value, path="provider_alert.scope")
        return value


class FrozenProviderQueryPlan(ContractModel):
    """Intent-derived, scope-bound plan accepted by a provider-backed QueryWorker."""

    contract_version: Literal["frozen-provider-query-plan.v1"] = (
        "frozen-provider-query-plan.v1"
    )
    plan_id: UUID
    intent_ref: UUID
    intent_digest: Sha256
    provider_baseline_ref: OpaqueRef
    alert_ref: OpaqueRef
    alert_descriptor_digest: Sha256
    authorized_scope_digest: Sha256
    asset_ref: CompilerAssetRef
    capability_ref: OpaqueRef
    schema_fingerprint: Sha256
    read_only_proof: ReadOnlyProof
    arguments: dict[str, JsonValue]
    collection_scope: CollectionScope
    expected_result_contract: ExpectedResultContract
    estimated_usage: EstimatedUsage
    compiler_version: NonEmptyStr
    plan_digest: Sha256

    @field_validator("arguments")
    @classmethod
    def reject_prearranged_query_hints(cls, value: dict[str, JsonValue]) -> dict[str, JsonValue]:
        _reject_prearranged_provider_hints(value, path="arguments")
        return value


class IntentCompilationKind(StrEnum):
    COMPILED = "COMPILED"
    REFINE = "REFINE"


class IntentCompilationResult(ContractModel):
    contract_version: Literal["intent-compilation-result.v1"] = (
        "intent-compilation-result.v1"
    )
    kind: IntentCompilationKind
    intent_ref: UUID
    compiler_version: NonEmptyStr
    input_digest: Sha256
    result_digest: Sha256
    frozen_query_plan: FrozenProviderQueryPlan | None = None
    refinement_feedback: IntentRefinementFeedback | None = None

    @model_validator(mode="after")
    def require_exactly_one_result(self) -> "IntentCompilationResult":
        if self.kind is IntentCompilationKind.COMPILED:
            if self.frozen_query_plan is None or self.refinement_feedback is not None:
                raise ValueError(
                    "COMPILED requires frozen_query_plan and forbids refinement_feedback"
                )
            if self.frozen_query_plan.intent_ref != self.intent_ref:
                raise ValueError("compiled plan intent_ref does not match result intent_ref")
        else:
            if self.refinement_feedback is None or self.frozen_query_plan is not None:
                raise ValueError(
                    "REFINE requires refinement_feedback and forbids frozen_query_plan"
                )
            if self.refinement_feedback.feedback.intent_ref != self.intent_ref:
                raise ValueError("refinement feedback intent_ref does not match result intent_ref")
        return self


class EvaluationMode(StrEnum):
    PROVIDER_BACKED = "PROVIDER_BACKED"
    OFFLINE_PROTOCOL_REGRESSION = "OFFLINE_PROTOCOL_REGRESSION"
    HISTORICAL_REPLAY = "HISTORICAL_REPLAY"


class EvaluationValidityStatus(StrEnum):
    PENDING = "PENDING"
    VALID = "VALID"
    INVALID = "INVALID"


class EvaluationInvalidReason(StrEnum):
    MODEL_CONFIGURATION_MISSING = "MODEL_CONFIGURATION_MISSING"
    MODEL_CALL_ZERO = "MODEL_CALL_ZERO"
    MODEL_PROVIDER_FAILED = "MODEL_PROVIDER_FAILED"
    OFFLINE_FALLBACK_ATTEMPTED = "OFFLINE_FALLBACK_ATTEMPTED"
    HIDDEN_TRUTH_EXPOSED = "HIDDEN_TRUTH_EXPOSED"
    CONFIGURATION_DRIFT = "CONFIGURATION_DRIFT"
    BASELINE_UNAVAILABLE = "BASELINE_UNAVAILABLE"
    TRACE_INCOMPLETE = "TRACE_INCOMPLETE"


class EvaluationValidity(ContractModel):
    contract_version: Literal["evaluation-validity.v1"] = "evaluation-validity.v1"
    status: EvaluationValidityStatus
    provider_backed: bool
    valid_model_invocation_count: int = Field(ge=0)
    offline_fallback_used: bool
    hidden_truth_exposed: bool
    configuration_digest_matches: bool
    eligible_for_capability_metrics: bool
    reason_codes: list[EvaluationInvalidReason] = Field(default_factory=list, max_length=20)

    @model_validator(mode="after")
    def enforce_metric_eligibility(self) -> "EvaluationValidity":
        valid_signals = (
            self.provider_backed
            and self.valid_model_invocation_count > 0
            and not self.offline_fallback_used
            and not self.hidden_truth_exposed
            and self.configuration_digest_matches
        )
        if self.status is EvaluationValidityStatus.VALID:
            if not valid_signals or not self.eligible_for_capability_metrics or self.reason_codes:
                raise ValueError(
                    "VALID evaluation does not satisfy provider-backed validity signals"
                )
        elif self.eligible_for_capability_metrics:
            raise ValueError("only VALID evaluations may enter capability metrics")
        elif self.status is EvaluationValidityStatus.INVALID and not self.reason_codes:
            raise ValueError("INVALID evaluation requires at least one reason code")
        return self


class EvaluationRunState(StrEnum):
    CREATED = "CREATED"
    RUNNING = "RUNNING"
    TERMINAL = "TERMINAL"
    FAILED = "FAILED"
    INVALID = "INVALID"


class EvaluationRun(ContractModel):
    contract_version: Literal["evaluation-run.v1"] = "evaluation-run.v1"
    evaluation_run_id: UUID
    task_id: UUID
    case_id: UUID
    provider_baseline_ref: OpaqueRef
    alert_ref: OpaqueRef
    alert_descriptor_digest: Sha256
    mode: EvaluationMode
    model_provider: NonEmptyStr
    model_id: NonEmptyStr
    model_revision: NonEmptyStr | None = None
    prompt_bundle_ref: OpaqueRef
    autonomy_policy_version_ref: OpaqueRef
    asset_ref: CompilerAssetRef
    capability_snapshot_ref: UUID
    budget_config_digest: Sha256
    sampling_config_digest: Sha256
    configuration_digest: Sha256
    state: EvaluationRunState
    created_at: datetime
    started_at: datetime | None = None
    ended_at: datetime | None = None
    validity: EvaluationValidity

    @field_validator("created_at", "started_at", "ended_at")
    @classmethod
    def require_timezone(cls, value: datetime | None) -> datetime | None:
        if value is not None and (value.tzinfo is None or value.utcoffset() is None):
            raise ValueError("evaluation timestamps must include an RFC3339 timezone")
        return value

    @model_validator(mode="after")
    def validate_mode_and_timestamps(self) -> "EvaluationRun":
        expected_provider_backed = self.mode is EvaluationMode.PROVIDER_BACKED
        if self.validity.provider_backed is not expected_provider_backed:
            raise ValueError("evaluation mode and validity provider_backed flag disagree")
        if self.started_at is not None and self.started_at < self.created_at:
            raise ValueError("evaluation started_at precedes created_at")
        if self.ended_at is not None and (
            self.started_at is None or self.ended_at < self.started_at
        ):
            raise ValueError("evaluation ended_at requires a non-later started_at")
        if (
            self.state is EvaluationRunState.INVALID
            and self.validity.status is not EvaluationValidityStatus.INVALID
        ):
            raise ValueError("INVALID run requires INVALID evaluation validity")
        return self


class CaseEventKind(StrEnum):
    CASE_CREATED = "CASE_CREATED"
    ACTIVATION = "ACTIVATION"
    SOP_DECISION = "SOP_DECISION"
    ROUND = "ROUND"
    QUERY_ACTION = "QUERY_ACTION"
    QUERY_ATTEMPT = "QUERY_ATTEMPT"
    RECEIPT = "RECEIPT"
    WAKEUP = "WAKEUP"
    EVIDENCE_REVIEW = "EVIDENCE_REVIEW"
    TREE_GRAPH_COMMIT = "TREE_GRAPH_COMMIT"
    CONCLUSION_ATTEMPT = "CONCLUSION_ATTEMPT"
    REPORT = "REPORT"
    WAITING = "WAITING"
    ERROR = "ERROR"


class CaseEvent(ContractModel):
    """Append-only UI event containing references, never raw evidence or reasoning payloads."""

    contract_version: Literal["case-event.v1"] = "case-event.v1"
    event_id: UUID
    evaluation_run_id: UUID
    case_id: UUID
    sequence: int = Field(ge=1)
    kind: CaseEventKind
    occurred_at: datetime
    state_version: int = Field(ge=0)
    commit_id: UUID | None = None
    phase: SopPhase | None = None
    lifecycle_status: LifecycleStatus | None = None
    subject_ref: OpaqueRef
    related_refs: list[OpaqueRef] = Field(default_factory=list, max_length=100)
    status_code: NonEmptyStr | None = None
    event_digest: Sha256

    @field_validator("occurred_at")
    @classmethod
    def require_timezone(cls, value: datetime) -> datetime:
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("case event timestamp must include an RFC3339 timezone")
        return value


__all__ = [
    "CaseEvent",
    "EvaluationRun",
    "EvaluationValidity",
    "FrozenProviderQueryPlan",
    "IntentCompilationResult",
    "InvestigationIntent",
    "ProviderAlertDescriptor",
    "ProviderBaselineVersion",
]
