"""Canonical case, round, action and attempt state snapshots."""

from typing import Literal
from uuid import UUID

from pydantic import Field

from invst.contracts.base import ContractModel, NonEmptyStr
from invst.contracts.enums import (
    AssetMode,
    ExternalActionStatus,
    InvestigationResult,
    LifecycleStatus,
    QueryActionState,
    QueryAttemptState,
    RoundState,
    SopPhase,
)


class CaseState(ContractModel):
    contract_version: Literal["case-state.v1"] = "case-state.v1"
    case_id: UUID
    deployment_id: UUID
    asset_mode: AssetMode
    lifecycle_status: LifecycleStatus
    sop_phase: SopPhase
    investigation_result: InvestigationResult | None = None
    state_version: int = Field(ge=0)
    external_action_status: ExternalActionStatus
    current_commit_id: UUID
    current_commit_seq: int = Field(ge=0)


class RoundStateSnapshot(ContractModel):
    contract_version: Literal["round-state.v1"] = "round-state.v1"
    round_id: UUID
    case_id: UUID
    round_no: int = Field(ge=0)
    input_commit_id: UUID
    state: RoundState
    action_set_digest: NonEmptyStr | None = None
    output_commit_id: UUID | None = None


class QueryActionStateSnapshot(ContractModel):
    contract_version: Literal["query-action-state.v1"] = "query-action-state.v1"
    action_id: UUID
    case_id: UUID
    round_id: UUID
    state: QueryActionState
    attempt_count: int = Field(ge=0)
    max_attempts: int = Field(gt=0)
    canonical_receipt_id: UUID | None = None


class QueryAttemptStateSnapshot(ContractModel):
    contract_version: Literal["query-attempt-state.v1"] = "query-attempt-state.v1"
    attempt_id: UUID
    action_id: UUID
    attempt_no: int = Field(gt=0)
    state: QueryAttemptState
    actual_calls: int = Field(ge=0)
    actual_rows: int = Field(ge=0)
    actual_bytes: int = Field(ge=0)
    actual_cost_units: int = Field(ge=0)
    receipt_id: UUID | None = None
