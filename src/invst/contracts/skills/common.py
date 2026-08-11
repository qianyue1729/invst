"""Shared phase invocation and activation-final contracts."""

from typing import Literal
from uuid import UUID

from pydantic import Field, JsonValue

from invst.contracts.base import (
    BoundedStr,
    ContractModel,
    NonEmptyStr,
    OpaqueRef,
    Sha256,
    TimeRange,
)
from invst.contracts.enums import (
    ActivationDisposition,
    AllowedAction,
    AssetMode,
    SopPhase,
)


class AssetContext(ContractModel):
    mode: AssetMode
    adapter_version_ref: OpaqueRef | None = None
    strategy_version_ref: OpaqueRef | None = None
    candidate_working_copy_ref: OpaqueRef | None = None
    candidate_digest: Sha256 | None = None


class AccessScope(ContractModel):
    deployment_id: UUID
    data_source_instance_ids: list[UUID] = Field(min_length=1, max_length=100)
    allowed_receipt_ids: list[UUID] = Field(default_factory=list, max_length=1000)
    allowed_time_range: TimeRange


class PhaseBudget(ContractModel):
    input_tokens_remaining: int = Field(ge=0)
    output_tokens_max: int = Field(gt=0)
    context_tool_calls_remaining: int = Field(ge=0)
    raw_records_remaining: int = Field(ge=0)


class ActivationBudget(ContractModel):
    model_steps_remaining: int = Field(ge=0)
    tool_calls_remaining: int = Field(ge=0)
    wall_time_ms_remaining: int = Field(ge=0)


class PhaseInvocationContext(ContractModel):
    contract_version: Literal["phase-invocation.v1"] = "phase-invocation.v1"
    invocation_id: UUID
    task_id: UUID
    subagent_thread_id: UUID
    activation_id: UUID
    canonical_phase: SopPhase
    state_version: int = Field(ge=0)
    phase_contract: NonEmptyStr
    autonomy_policy_version: NonEmptyStr
    case_id: UUID
    round_id: UUID | None = None
    commit_id: UUID
    tree_version: int = Field(ge=0)
    graph_version: int = Field(ge=0)
    asset_context: AssetContext
    access_scope: AccessScope
    budget: PhaseBudget
    allowed_actions: list[AllowedAction] = Field(max_length=32)
    activation_budget: ActivationBudget
    task: dict[str, JsonValue]
    prior_failures: list[dict[str, JsonValue]] = Field(default_factory=list, max_length=32)
    output_schema: NonEmptyStr


class AgentWorkingSummary(ContractModel):
    objective: BoundedStr
    selected_frontier_refs: list[UUID] = Field(default_factory=list, max_length=100)
    pending_semantic_action: BoundedStr | None = None
    canonical_refs: list[OpaqueRef] = Field(default_factory=list, max_length=200)


class ActivationFinal(ContractModel):
    contract_version: Literal["activation-final.v1"] = "activation-final.v1"
    activation_id: UUID
    observed_state_version: int = Field(ge=0)
    disposition: ActivationDisposition
    reason_code: NonEmptyStr
    working_summary: AgentWorkingSummary


class UntrustedDataBlock(ContractModel):
    block_id: UUID
    trust: Literal["UNTRUSTED_EXTERNAL_DATA"] = "UNTRUSTED_EXTERNAL_DATA"
    source_ref: OpaqueRef
    media_type: NonEmptyStr
    sha256: Sha256
    content_json_string: str


class RuntimeTaskEnvelope(ContractModel):
    message_type: Literal["runtime_task_envelope.v1"] = "runtime_task_envelope.v1"
    control: PhaseInvocationContext
    untrusted_data_blocks: list[UntrustedDataBlock] = Field(default_factory=list, max_length=20)
