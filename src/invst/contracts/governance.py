"""Candidate onboarding and independent governance decision contracts."""

from enum import StrEnum
from typing import Literal
from uuid import UUID

from pydantic import Field, JsonValue, model_validator

from invst.contracts.base import BoundedStr, ContractModel, NonEmptyStr, OpaqueRef, Sha256


class ReviewDecision(StrEnum):
    APPROVE = "APPROVE"
    REJECT = "REJECT"
    RETURN_FOR_EDIT = "RETURN_FOR_EDIT"


class ReviewerActor(ContractModel):
    actor_id: NonEmptyStr
    deployment_id: UUID
    roles: list[Literal["CASE_REVIEWER", "ASSET_APPROVER", "ASSET_ADMIN"]] = Field(
        min_length=1, max_length=3
    )


class CaseEscalationDecisionInput(ContractModel):
    decision: ReviewDecision
    reason: BoundedStr
    effect_key: OpaqueRef


class AssetPromotionDecisionInput(ContractModel):
    decision: ReviewDecision
    reason: BoundedStr
    effect_key: OpaqueRef


class ReviewDisplayRefs(ContractModel):
    query_summary_refs: list[OpaqueRef] = Field(max_length=100)
    receipt_refs: list[UUID] = Field(max_length=100)
    field_mapping_refs: list[OpaqueRef] = Field(max_length=100)
    failure_summary_refs: list[OpaqueRef] = Field(max_length=100)


class ReviewSessionRef(ContractModel):
    contract_version: Literal["review-session-ref.v1"] = "review-session-ref.v1"
    review_session_id: UUID
    case_id: UUID
    proof_id: UUID
    candidate_id: UUID
    candidate_digest: Sha256
    review_digest: Sha256
    state_version: int = Field(ge=0)


class HumanWaitInterrupt(ContractModel):
    contract_version: Literal["human-wait-interrupt.v1"] = "human-wait-interrupt.v1"
    case_id: UUID
    review_session_id: UUID
    state_version: int = Field(ge=0)


class SubmitReviewDecisionsRequest(ContractModel):
    contract_version: Literal["submit-review-decisions-request.v1"] = (
        "submit-review-decisions-request.v1"
    )
    review_session_id: UUID
    review_digest: Sha256
    current_candidate_digest: Sha256
    actor: ReviewerActor
    case_escalation: CaseEscalationDecisionInput | None = None
    asset_promotion: AssetPromotionDecisionInput | None = None

    @model_validator(mode="after")
    def require_a_decision(self) -> "SubmitReviewDecisionsRequest":
        if self.case_escalation is None and self.asset_promotion is None:
            raise ValueError("at least one independent decision is required")
        return self


class SubmitReviewDecisionsResult(ContractModel):
    contract_version: Literal["submit-review-decisions-result.v1"] = (
        "submit-review-decisions-result.v1"
    )
    review_session_id: UUID
    case_decision_id: UUID | None = None
    asset_decision_id: UUID | None = None
    approved_asset_version_id: UUID | None = None
    wakeup_event_id: UUID
    subagent_thread_id: UUID


class CandidateWorkingCopyRef(ContractModel):
    contract_version: Literal["candidate-working-copy-ref.v1"] = (
        "candidate-working-copy-ref.v1"
    )
    candidate_id: UUID
    deployment_id: UUID
    data_source_instance_id: UUID
    capability_snapshot_id: UUID
    content_digest: Sha256
    status: Literal["ACTIVE", "PROMOTED", "DISCARDED"]
    adapter: dict[str, JsonValue]
    strategy: dict[str, JsonValue]
    combination: dict[str, JsonValue]
