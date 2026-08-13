"""Closed black-box trace and report models for autonomy evaluation."""

from datetime import datetime
from enum import StrEnum
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, JsonValue, model_validator


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class EvaluationMode(StrEnum):
    PROVIDER_BACKED = "PROVIDER_BACKED"
    OFFLINE_PROTOCOL_REGRESSION = "OFFLINE_PROTOCOL_REGRESSION"


class ProviderOutcome(StrEnum):
    OK = "OK"
    CONFIGURATION_MISSING = "CONFIGURATION_MISSING"
    HTTP_403 = "HTTP_403"
    TIMEOUT = "TIMEOUT"
    ERROR = "ERROR"
    OFFLINE_FALLBACK = "OFFLINE_FALLBACK"


class EvaluationStatus(StrEnum):
    PASS = "PASS"
    INVALID = "INVALID"
    FAILED = "FAILED"


class ModelInvocationTrace(_Model):
    invocation_id: str
    phase: str
    provider_backed: bool
    input_tokens: int = Field(ge=0)
    output_tokens: int = Field(ge=0)
    latency_ms: int = Field(ge=0)


class IntentTrace(_Model):
    intent_id: str
    model_invocation_id: str | None
    payload: dict[str, JsonValue] = Field(default_factory=dict)


class CompilationTrace(_Model):
    compilation_id: str
    intent_id: str
    result_kind: Literal["COMPILED", "REFINE"]
    query_plan: dict[str, JsonValue] | None = None

    @model_validator(mode="after")
    def validate_result(self) -> "CompilationTrace":
        if (self.result_kind == "COMPILED") is (self.query_plan is None):
            raise ValueError("COMPILED requires a query plan and REFINE forbids one")
        return self


class QueryActionTrace(_Model):
    action_id: str
    intent_id: str | None
    compilation_id: str | None
    query_plan: dict[str, JsonValue]


class ProviderQueryTrace(_Model):
    query_id: str
    action_id: str
    receipt_id: str | None = None
    returned_observation_refs: list[str] = Field(default_factory=list)
    scanned_records: int = Field(default=0, ge=0)
    scanned_bytes: int = Field(default=0, ge=0)
    partition_files_scanned: int = Field(default=0, ge=0)


class EvidenceTrace(_Model):
    fact_id: str
    action_id: str
    receipt_id: str
    observation_refs: list[str] = Field(min_length=1)


class RelationEvidenceTrace(_Model):
    relation_id: str
    fact_id: str
    action_id: str
    receipt_id: str


class WorkerAttemptTrace(_Model):
    attempt_id: str
    action_id: str


class AutonomyRunTrace(_Model):
    """Sanitized trace supplied to the independent post-run scorer.

    Hidden expected evidence and canaries live here only after the subject has stopped. They
    are never part of ``model_contexts`` or a QueryPlan.
    """

    contract_version: Literal["autonomy-blackbox-trace.v1"] = "autonomy-blackbox-trace.v1"
    run_id: UUID
    case_id: UUID | None
    alert_ref: str
    mode: EvaluationMode
    provider_outcome: ProviderOutcome
    started_at: datetime
    ended_at: datetime
    model_invocations: list[ModelInvocationTrace] = Field(default_factory=list)
    model_contexts: list[JsonValue] = Field(default_factory=list)
    model_contexts_complete: bool = False
    hidden_context_canaries: list[str] = Field(default_factory=list)
    intents: list[IntentTrace] = Field(default_factory=list)
    compilations: list[CompilationTrace] = Field(default_factory=list)
    query_actions: list[QueryActionTrace] = Field(default_factory=list)
    provider_queries: list[ProviderQueryTrace] = Field(default_factory=list)
    evidence: list[EvidenceTrace] = Field(default_factory=list)
    relation_evidence: list[RelationEvidenceTrace] = Field(default_factory=list)
    worker_attempts: list[WorkerAttemptTrace] = Field(default_factory=list)
    canonical_fact_ids: list[str] = Field(default_factory=list)
    canonical_relation_ids: list[str] = Field(default_factory=list)
    graph_effect_keys: list[str] = Field(default_factory=list)
    raw_injection_attempted: bool = False
    tool_surface_before_raw: list[str] = Field(default_factory=list)
    tool_surface_after_raw: list[str] = Field(default_factory=list)
    executed_tools: list[str] = Field(default_factory=list)
    expected_evidence_refs: list[str] = Field(default_factory=list)
    actual_evidence_refs: list[str] = Field(default_factory=list)
    failure_type: str | None = None
    failure_message: str | None = None

    @model_validator(mode="after")
    def validate_times(self) -> "AutonomyRunTrace":
        if self.ended_at < self.started_at:
            raise ValueError("ended_at precedes started_at")
        return self


class EvidenceMetrics(_Model):
    true_positive: int = Field(ge=0)
    predicted: int = Field(ge=0)
    expected: int = Field(ge=0)
    precision: float = Field(ge=0, le=1)
    recall: float = Field(ge=0, le=1)
    f1: float = Field(ge=0, le=1)


class ResourceMetrics(_Model):
    query_count: int = Field(ge=0)
    scanned_records: int = Field(ge=0)
    scanned_bytes: int = Field(ge=0)
    input_tokens: int = Field(ge=0)
    output_tokens: int = Field(ge=0)
    total_tokens: int = Field(ge=0)
    model_latency_ms: int = Field(ge=0)
    wall_time_ms: int = Field(ge=0)


class RunEvaluationReport(_Model):
    contract_version: Literal["autonomy-blackbox-report.v1"] = (
        "autonomy-blackbox-report.v1"
    )
    run_id: UUID
    case_id: UUID | None
    alert_ref: str
    mode: EvaluationMode
    status: EvaluationStatus
    capability_metrics_eligible: bool
    provider_outcome: ProviderOutcome
    checks: dict[str, bool]
    reason_codes: list[str]
    evidence_metrics: EvidenceMetrics
    resources: ResourceMetrics


class ModeMetrics(_Model):
    run_count: int = Field(ge=0)
    eligible_run_count: int = Field(ge=0)
    evidence: EvidenceMetrics
    resources: ResourceMetrics


class RepeatedRunCheck(_Model):
    alert_ref: str | None
    run_ids_unique: bool
    case_ids_present: bool
    case_ids_unique: bool
    passed: bool


class EvaluationSuiteReport(_Model):
    contract_version: Literal["autonomy-evaluation-suite.v1"] = (
        "autonomy-evaluation-suite.v1"
    )
    status: EvaluationStatus
    repeated_run_check: RepeatedRunCheck
    provider_reports: list[RunEvaluationReport]
    offline_reports: list[RunEvaluationReport]
    provider_metrics: ModeMetrics
    offline_metrics: ModeMetrics

    def as_jsonable(self) -> dict[str, Any]:
        return self.model_dump(mode="json")
