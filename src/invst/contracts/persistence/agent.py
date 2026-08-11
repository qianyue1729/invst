"""Agent dispatch, activation, wakeup and SOP-decision persistence contracts."""

from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import Field, JsonValue, model_validator

from invst.contracts.base import BoundedStr, ContractModel, NonEmptyStr, OpaqueRef, Sha256
from invst.contracts.enums import (
    ActivationState,
    DispatchStatus,
    ErrorScope,
    SopDecisionResult,
    SopPhase,
    WakeupKind,
    WakeupState,
    YieldReason,
)


class AgentDispatch(ContractModel):
    contract_version: Literal["agent-dispatch.v1"] = "agent-dispatch.v1"
    dispatch_id: UUID
    deployment_id: UUID
    case_id: UUID
    task_id: UUID
    main_thread_id: OpaqueRef
    subagent_thread_id: UUID
    subagent_graph_id: OpaqueRef
    start_effect_key: NonEmptyStr
    runtime_status: DispatchStatus
    created_at: datetime
    last_wakeup_at: datetime | None = None
    terminal_at: datetime | None = None


class AgentActivation(ContractModel):
    contract_version: Literal["agent-activation.v1"] = "agent-activation.v1"
    activation_id: UUID
    dispatch_id: UUID
    case_id: UUID
    subagent_thread_id: UUID
    trigger_event_id: UUID | None = None
    input_state_version: int = Field(ge=0)
    output_state_version: int | None = Field(default=None, ge=0)
    input_phase: SopPhase
    output_phase: SopPhase | None = None
    state: ActivationState
    lease_owner: NonEmptyStr | None = None
    lease_token: NonEmptyStr | None = None
    lease_expires_at: datetime | None = None
    budget: dict[str, JsonValue]
    usage: dict[str, JsonValue] = Field(default_factory=dict)
    yield_reason: YieldReason | None = None
    checkpoint_ref: OpaqueRef | None = None
    working_summary_digest: Sha256 | None = None
    error_scope: ErrorScope | None = None
    error_code: NonEmptyStr | None = None
    started_at: datetime | None = None
    ended_at: datetime | None = None

    @model_validator(mode="after")
    def validate_lease_and_terminal_fields(self) -> "AgentActivation":
        if self.state in {ActivationState.LEASED, ActivationState.RUNNING} and not (
            self.lease_owner and self.lease_token and self.lease_expires_at
        ):
            raise ValueError("leased/running activation requires complete lease fields")
        if self.state in {
            ActivationState.YIELDED,
            ActivationState.COMPLETED,
            ActivationState.FAILED,
            ActivationState.SUPERSEDED,
        } and (self.output_state_version is None or self.output_phase is None):
            raise ValueError("terminal activation record requires output version and phase")
        return self


class WakeupEvent(ContractModel):
    contract_version: Literal["wakeup-event.v1"] = "wakeup-event.v1"
    event_id: UUID
    case_id: UUID
    dispatch_id: UUID
    kind: WakeupKind
    source_ref: OpaqueRef
    source_state_version: int = Field(ge=0)
    dedupe_key: NonEmptyStr
    state: WakeupState
    attempts: int = Field(ge=0)
    max_attempts: int = Field(gt=0)
    lease_token: NonEmptyStr | None = None
    lease_expires_at: datetime | None = None
    created_at: datetime
    consumed_at: datetime | None = None

    @model_validator(mode="after")
    def validate_attempts(self) -> "WakeupEvent":
        if self.attempts > self.max_attempts:
            raise ValueError("wakeup attempts exceed max_attempts")
        return self


class SopDecision(ContractModel):
    contract_version: Literal["sop-decision.v1"] = "sop-decision.v1"
    sop_decision_id: UUID
    case_id: UUID
    activation_id: UUID
    tool_call_id: NonEmptyStr
    input_state_version: int = Field(ge=0)
    input_phase: SopPhase
    semantic_action: NonEmptyStr
    payload_ref: OpaqueRef
    payload_digest: Sha256
    rationale: BoundedStr
    result: SopDecisionResult
    output_state_version: int | None = Field(default=None, ge=0)
    effect_key: NonEmptyStr | None = None
    effect_refs: list[OpaqueRef] = Field(default_factory=list, max_length=100)
    error_scope: ErrorScope | None = None
    error_code: NonEmptyStr | None = None
    created_at: datetime

    @model_validator(mode="after")
    def validate_result_fields(self) -> "SopDecision":
        if self.result is SopDecisionResult.ACCEPTED:
            if self.output_state_version is None or self.effect_key is None:
                raise ValueError("accepted SOP decision requires output version and effect key")
        elif self.error_scope is None or self.error_code is None:
            raise ValueError("rejected/superseded SOP decision requires typed error")
        return self
