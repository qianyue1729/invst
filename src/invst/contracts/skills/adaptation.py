"""Capability-adaptation candidate contract."""

from enum import StrEnum
from typing import Literal
from uuid import UUID

from pydantic import Field, JsonValue

from invst.contracts.base import BoundedStr, ContractModel, NonEmptyStr, OpaqueRef, Sha256


class ReadOnlyAssessment(StrEnum):
    DECLARED_READ_ONLY = "DECLARED_READ_ONLY"
    NOT_PROVABLE = "NOT_PROVABLE"
    WRITE_CAPABLE = "WRITE_CAPABLE"


class Confidence(StrEnum):
    HIGH = "HIGH"
    MEDIUM = "MEDIUM"
    LOW = "LOW"


class TimeSemantics(StrEnum):
    NONE = "NONE"
    EVENT_TIME = "EVENT_TIME"
    INGEST_TIME = "INGEST_TIME"
    WINDOW_BOUNDARY = "WINDOW_BOUNDARY"


class CandidateRecommendation(StrEnum):
    SAVE_CANDIDATE = "SAVE_CANDIDATE"
    NO_SAFE_READONLY_CAPABILITY = "NO_SAFE_READONLY_CAPABILITY"
    NEEDS_METADATA = "NEEDS_METADATA"


class CapabilityInterpretation(ContractModel):
    capability_ref: OpaqueRef
    read_only_assessment: ReadOnlyAssessment
    semantic_summary: BoundedStr
    supported_evidence_types: list[NonEmptyStr] = Field(max_length=100)
    metadata_evidence_refs: list[OpaqueRef] = Field(min_length=1, max_length=100)
    uncertainties: list[BoundedStr] = Field(default_factory=list, max_length=100)


class FieldSemantic(ContractModel):
    source_schema_path: NonEmptyStr
    canonical_concept: NonEmptyStr
    value_type: NonEmptyStr
    entity_role: NonEmptyStr
    time_semantics: TimeSemantics
    metadata_evidence_refs: list[OpaqueRef] = Field(min_length=1, max_length=100)
    confidence: Confidence
    review_note: BoundedStr


class ParameterBinding(ContractModel):
    intent_path: NonEmptyStr
    tool_input_path: NonEmptyStr
    transform: Literal["IDENTITY", "ARRAY", "RFC3339"]


class QueryRecipe(ContractModel):
    recipe_ref: OpaqueRef
    tool_ref: OpaqueRef
    fills_gap_types: list[NonEmptyStr] = Field(min_length=1, max_length=100)
    required_intent_fields: list[NonEmptyStr] = Field(max_length=100)
    parameter_bindings: list[ParameterBinding] = Field(max_length=100)
    fixed_constraints: dict[str, JsonValue]
    result_schema_paths: list[NonEmptyStr] = Field(min_length=1, max_length=100)
    expected_evidence_types: list[NonEmptyStr] = Field(min_length=1, max_length=100)
    known_failure_modes: list[BoundedStr] = Field(default_factory=list, max_length=100)


class StrategyDraft(ContractModel):
    entry_path_requirements: list[NonEmptyStr] = Field(max_length=100)
    identity_constraints: list[BoundedStr] = Field(max_length=100)
    time_constraints: list[BoundedStr] = Field(max_length=100)
    allowed_observed_relation_types: list[NonEmptyStr] = Field(max_length=100)


class UnresolvedItem(ContractModel):
    kind: Literal["FIELD_SEMANTICS", "QUERY_RECIPE", "POLICY"]
    description: BoundedStr
    blocks: list[OpaqueRef] = Field(max_length=100)


class CapabilityAdaptationOutput(ContractModel):
    contract_version: Literal["capability-adaptation-output.v1"] = "capability-adaptation-output.v1"
    capability_snapshot_ref: UUID
    base_candidate_digest: Sha256 | None = None
    capability_interpretations: list[CapabilityInterpretation] = Field(max_length=100)
    field_semantics: list[FieldSemantic] = Field(max_length=1000)
    query_recipes: list[QueryRecipe] = Field(max_length=100)
    strategy_draft: StrategyDraft
    unresolved_items: list[UnresolvedItem] = Field(default_factory=list, max_length=100)
    recommended_action: CandidateRecommendation
