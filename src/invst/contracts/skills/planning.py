"""Platform-neutral frontier planning output."""

from enum import StrEnum
from typing import Literal
from uuid import UUID

from pydantic import Field, model_validator

from invst.contracts.base import BoundedStr, ContractModel, NonEmptyStr, OpaqueRef, TimeRange
from invst.contracts.enums import InvestigationResult


class PlanningDecision(StrEnum):
    PROPOSE_INTENTS = "PROPOSE_INTENTS"
    REQUEST_CONCLUSION = "REQUEST_CONCLUSION"


class BranchStatusSuggestion(StrEnum):
    CONTINUE = "CONTINUE"
    EXHAUSTED = "EXHAUSTED"
    BLOCKED = "BLOCKED"
    EXCLUDED = "EXCLUDED"


class EntityType(StrEnum):
    HOST = "HOST"
    ACCOUNT = "ACCOUNT"
    IP = "IP"
    DOMAIN = "DOMAIN"
    URL = "URL"
    FILE = "FILE"
    PROCESS = "PROCESS"
    CLOUD_RESOURCE = "CLOUD_RESOURCE"


class BranchAssessment(ContractModel):
    branch_ref: UUID
    status_suggestion: BranchStatusSuggestion
    reason: BoundedStr
    supporting_refs: list[OpaqueRef] = Field(max_length=100)


class TargetEntity(ContractModel):
    entity_type: EntityType
    canonical_value: NonEmptyStr
    source_ref: OpaqueRef


class IntentTimeSemantics(TimeRange):
    anchor_refs: list[OpaqueRef] = Field(default_factory=list, max_length=100)


class NarrowingClaim(ContractModel):
    narrowed_dimensions: list[Literal["TIME", "ENTITIES", "FIELDS", "RESULT_SCALE"]] = Field(
        default_factory=list, max_length=4
    )
    unchanged_dimensions: list[NonEmptyStr] = Field(default_factory=list, max_length=20)


class InvestigationIntent(ContractModel):
    contract_version: Literal["investigation-intent.v1"] = "investigation-intent.v1"
    client_ref: OpaqueRef
    gap_ref: UUID
    target_entities: list[TargetEntity] = Field(min_length=1, max_length=100)
    relation_or_activity: BoundedStr
    time_semantics: IntentTimeSemantics
    expected_evidence_types: list[NonEmptyStr] = Field(min_length=1, max_length=100)
    reason: BoundedStr
    priority: int = Field(ge=1, le=100)
    narrowing_parent_intent_ref: UUID | None = None
    narrowing_claim: NarrowingClaim


class ConclusionRequest(ContractModel):
    reason: BoundedStr
    candidate_statuses: list[InvestigationResult] = Field(min_length=1, max_length=3)
    focus_gap_refs: list[UUID] = Field(default_factory=list, max_length=100)


class FrontierPlanningOutput(ContractModel):
    contract_version: Literal["frontier-planning-output.v1"] = "frontier-planning-output.v1"
    decision: PlanningDecision
    branch_assessments: list[BranchAssessment] = Field(default_factory=list, max_length=100)
    intents: list[InvestigationIntent] = Field(default_factory=list, max_length=20)
    conclusion_request: ConclusionRequest | None = None

    @model_validator(mode="after")
    def require_exactly_one_decision_payload(self) -> "FrontierPlanningOutput":
        if self.decision is PlanningDecision.PROPOSE_INTENTS:
            if not self.intents or self.conclusion_request is not None:
                raise ValueError("PROPOSE_INTENTS requires intents and forbids conclusion_request")
        elif self.intents or self.conclusion_request is None:
            raise ValueError("REQUEST_CONCLUSION requires conclusion_request and forbids intents")
        return self
