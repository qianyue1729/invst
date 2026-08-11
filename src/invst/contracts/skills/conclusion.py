"""Case-conclusion candidate contract."""

from typing import Literal
from uuid import UUID

from pydantic import Field, model_validator

from invst.contracts.base import BoundedStr, ContractModel, NonEmptyStr, OpaqueRef
from invst.contracts.enums import ErrorScope, InvestigationResult
from invst.contracts.skills.adaptation import Confidence


class RankingFactors(ContractModel):
    evidence_completeness: Confidence
    alert_relevance: Confidence
    explanatory_power: Confidence


class EntryPathCandidate(ContractModel):
    path_ref: OpaqueRef
    ordered_entity_refs: list[UUID] = Field(min_length=1, max_length=1000)
    ordered_relation_refs: list[UUID] = Field(max_length=1000)
    observed_fact_refs: list[UUID] = Field(min_length=1, max_length=1000)
    receipt_refs: list[UUID] = Field(min_length=1, max_length=1000)
    alert_link_refs: list[OpaqueRef] = Field(min_length=1, max_length=100)
    entry_entity_ref: UUID
    target_entity_refs: list[UUID] = Field(min_length=1, max_length=100)
    ranking_factors: RankingFactors
    limitations: list[BoundedStr] = Field(default_factory=list, max_length=100)


class ExcludedBranch(ContractModel):
    branch_ref: UUID
    reason: BoundedStr
    supporting_refs: list[UUID] = Field(default_factory=list, max_length=100)


class RemainingGap(ContractModel):
    gap_ref: UUID
    description: BoundedStr
    verifiable: bool


class BlockReason(ContractModel):
    scope: ErrorScope | None = None
    code: NonEmptyStr | None = None
    refs: list[OpaqueRef] = Field(default_factory=list, max_length=100)

    @model_validator(mode="after")
    def scope_and_code_are_paired(self) -> "BlockReason":
        if (self.scope is None) != (self.code is None):
            raise ValueError("block reason scope and code must both be set or both be null")
        return self


class CaseConclusionOutput(ContractModel):
    contract_version: Literal["case-conclusion-output.v1"] = "case-conclusion-output.v1"
    recommended_terminal: InvestigationResult
    strategy_version_ref: OpaqueRef
    entry_path_candidates: list[EntryPathCandidate] = Field(default_factory=list, max_length=100)
    recommended_primary_path_ref: OpaqueRef | None = None
    excluded_branches: list[ExcludedBranch] = Field(default_factory=list, max_length=1000)
    remaining_gaps: list[RemainingGap] = Field(default_factory=list, max_length=1000)
    block_reason: BlockReason
    human_readable_summary: BoundedStr

    @model_validator(mode="after")
    def validate_success_and_primary_path(self) -> "CaseConclusionOutput":
        path_refs = {path.path_ref for path in self.entry_path_candidates}
        if self.recommended_terminal is InvestigationResult.SUCCEEDED:
            if not path_refs:
                raise ValueError("SUCCEEDED requires at least one entry path")
            if self.recommended_primary_path_ref not in path_refs:
                raise ValueError("SUCCEEDED primary path must reference an entry path")
        elif (
            self.recommended_primary_path_ref is not None
            and self.recommended_primary_path_ref not in path_refs
        ):
            raise ValueError("primary path must reference an entry path")
        if (
            self.recommended_terminal is InvestigationResult.BLOCKED
            and self.block_reason.scope is None
        ):
            raise ValueError("BLOCKED requires a typed block reason")
        return self
