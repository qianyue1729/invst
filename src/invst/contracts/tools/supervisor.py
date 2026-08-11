"""Main Agent-visible Supervisor Plane contracts."""

from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import Field, model_validator

from invst.contracts.base import BoundedStr, ContractModel, NonEmptyStr, OpaqueRef
from invst.contracts.enums import (
    DispatchStatus,
    ExternalActionStatus,
    InvestigationResult,
    LifecycleStatus,
    SopPhase,
)
from invst.contracts.skills.planning import EntityType


class InitialEntityRef(ContractModel):
    entity_type: EntityType
    canonical_value: NonEmptyStr
    source_ref: OpaqueRef


class StartAlertTracingRequest(ContractModel):
    contract_version: Literal["start-alert-tracing-request.v1"] = "start-alert-tracing-request.v1"
    alert_external_ref: NonEmptyStr
    alert_source_instance_id: UUID
    allowed_time_start: datetime
    allowed_time_end: datetime
    initial_entities: list[InitialEntityRef] = Field(min_length=1, max_length=100)
    user_reason: BoundedStr

    @model_validator(mode="after")
    def validate_time_range(self) -> "StartAlertTracingRequest":
        if self.allowed_time_start.tzinfo is None or self.allowed_time_end.tzinfo is None:
            raise ValueError("alert tracing time range requires timezone-aware timestamps")
        if self.allowed_time_end < self.allowed_time_start:
            raise ValueError("alert tracing time range end precedes start")
        return self


class StartAlertTracingResult(ContractModel):
    contract_version: Literal["start-alert-tracing-result.v1"] = "start-alert-tracing-result.v1"
    task_id: UUID
    case_id: UUID
    status: Literal["QUEUED", "RUNNING"]


class TaskStatus(ContractModel):
    contract_version: Literal["alert-tracing-task-status.v1"] = "alert-tracing-task-status.v1"
    task_id: UUID
    case_id: UUID
    runtime_status: DispatchStatus
    lifecycle_status: LifecycleStatus
    phase: SopPhase
    investigation_result: InvestigationResult | None = None
    external_action_status: ExternalActionStatus
    state_version: int = Field(ge=0)
    waiting_reason: NonEmptyStr | None = None
    progress_summary: BoundedStr
    report_available: bool


class TaskListResult(ContractModel):
    contract_version: Literal["alert-tracing-task-list.v1"] = "alert-tracing-task-list.v1"
    items: list[TaskStatus] = Field(max_length=100)
    next_cursor: NonEmptyStr | None = None


class ReportEntity(ContractModel):
    entity_id: UUID
    entity_type: EntityType
    display_value: NonEmptyStr


class ReportRelation(ContractModel):
    relation_id: UUID
    relation_type: NonEmptyStr
    from_entity_id: UUID
    to_entity_id: UUID
    observed_fact_ref: UUID
    receipt_ref: UUID


class ReportPath(ContractModel):
    entities: list[ReportEntity] = Field(min_length=1, max_length=1000)
    relations: list[ReportRelation] = Field(max_length=1000)


class AlertTracingReport(ContractModel):
    contract_version: Literal["alert-tracing-report.v1"] = "alert-tracing-report.v1"
    task_id: UUID
    case_id: UUID
    result: InvestigationResult
    main_path: ReportPath
    other_valid_paths: list[ReportPath] = Field(default_factory=list, max_length=100)
    fact_refs: list[UUID] = Field(max_length=1000)
    receipt_refs: list[UUID] = Field(max_length=1000)
    excluded_branch_refs: list[UUID] = Field(default_factory=list, max_length=1000)
    missing_evidence: list[BoundedStr] = Field(default_factory=list, max_length=1000)
    strategy_version_ref: OpaqueRef
    asset_bundle_version_id: UUID
    external_action_status: ExternalActionStatus
    generated_at: datetime
