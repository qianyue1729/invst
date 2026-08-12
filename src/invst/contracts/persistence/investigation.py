"""Canonical immutable investigation-tree document."""

from typing import Literal
from uuid import UUID

from pydantic import Field

from invst.contracts.base import BoundedStr, ContractModel, OpaqueRef


class InvestigationGap(ContractModel):
    gap_ref: UUID
    description: BoundedStr
    status: Literal["OPEN", "PLANNED", "FILLED", "EXHAUSTED", "BLOCKED"]
    source_refs: list[OpaqueRef] = Field(default_factory=list, max_length=100)


class InvestigationHypothesis(ContractModel):
    hypothesis_ref: UUID
    statement: BoundedStr
    status: Literal["ACTIVE", "SUPPORTED", "REJECTED", "SUPERSEDED"]
    supporting_refs: list[OpaqueRef] = Field(default_factory=list, max_length=100)
    suggested_gap_ref: UUID | None = None


class InvestigationBranch(ContractModel):
    branch_ref: UUID
    label: BoundedStr
    status: Literal["ACTIVE", "EXHAUSTED", "BLOCKED", "EXCLUDED", "COMPLETE"]
    parent_branch_ref: UUID | None = None
    gap_refs: list[UUID] = Field(default_factory=list, max_length=100)
    hypothesis_refs: list[UUID] = Field(default_factory=list, max_length=100)
    evidence_refs: list[OpaqueRef] = Field(default_factory=list, max_length=1000)
    reason: BoundedStr


class CompletedInvestigationRound(ContractModel):
    round_id: UUID
    round_no: int = Field(gt=0)
    receipt_refs: list[UUID] = Field(default_factory=list, max_length=100)
    admitted_fact_refs: list[UUID] = Field(default_factory=list, max_length=1000)


class InvestigationTreeDocument(ContractModel):
    contract_version: Literal["investigation-tree.v1"] = "investigation-tree.v1"
    objective: BoundedStr
    initial_entity_refs: list[OpaqueRef] = Field(min_length=1, max_length=100)
    external_claim_refs: list[OpaqueRef] = Field(default_factory=list, max_length=100)
    root_branch_ref: UUID
    branches: list[InvestigationBranch] = Field(min_length=1, max_length=1000)
    gaps: list[InvestigationGap] = Field(default_factory=list, max_length=1000)
    hypotheses: list[InvestigationHypothesis] = Field(default_factory=list, max_length=1000)
    active_frontier_refs: list[UUID] = Field(default_factory=list, max_length=100)
    pruned_branch_refs: list[UUID] = Field(default_factory=list, max_length=1000)
    completed_rounds: list[CompletedInvestigationRound] = Field(
        default_factory=list, max_length=1000
    )
    conclusion_ready: bool
