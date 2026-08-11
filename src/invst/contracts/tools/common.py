"""Host-injected request metadata and typed Gateway response envelopes."""

from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import Field, JsonValue

from invst.contracts.base import BoundedStr, ContractModel, NonEmptyStr, OpaqueRef
from invst.contracts.enums import (
    ActivationDirective,
    ActorType,
    AllowedAction,
    ErrorScope,
    SopPhase,
)


class Actor(ContractModel):
    type: ActorType
    id: NonEmptyStr


class RequestMetadata(ContractModel):
    contract_version: Literal["request-metadata.v1"] = "request-metadata.v1"
    request_id: UUID
    trace_id: NonEmptyStr
    actor: Actor
    task_id: UUID | None = None
    subagent_thread_id: UUID | None = None
    activation_id: UUID | None = None
    case_id: UUID | None = None
    round_id: UUID | None = None
    commit_id: UUID | None = None
    canonical_phase: SopPhase | None = None
    expected_state_version: int = Field(ge=0)
    autonomy_policy_version: NonEmptyStr | None = None
    effect_key: NonEmptyStr | None = None
    tool_call_id: NonEmptyStr | None = None
    deadline: datetime


class ToolError(ContractModel):
    scope: ErrorScope
    code: NonEmptyStr
    message: BoundedStr
    retryable: bool
    refs: list[OpaqueRef] = Field(default_factory=list, max_length=100)
    details: dict[str, JsonValue] = Field(default_factory=dict)


class CanonicalGatewayState(ContractModel):
    case_id: UUID
    state_version: int = Field(ge=0)
    phase: SopPhase
    commit_id: UUID
    allowed_actions: list[AllowedAction] = Field(max_length=32)


class GatewayResponse(ContractModel):
    contract_version: Literal["gateway-response.v1"] = "gateway-response.v1"
    result: dict[str, JsonValue] = Field(default_factory=dict)
    canonical: CanonicalGatewayState
    activation_directive: ActivationDirective
    yield_reason: NonEmptyStr | None = None
    effect_refs: list[OpaqueRef] = Field(default_factory=list, max_length=100)
    error: ToolError | None = None
