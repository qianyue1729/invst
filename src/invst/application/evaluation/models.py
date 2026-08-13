"""Closed input models and host-owned evaluation configuration."""

from dataclasses import dataclass
from typing import Any, Literal
from uuid import UUID

from pydantic import Field

from invst.contracts.autonomy import (
    EvaluationInvalidReason,
    EvaluationRun,
    ProviderAlertDescriptor,
    ProviderBaselineVersion,
)
from invst.contracts.base import ContractModel, OpaqueRef, Sha256


class StartEvaluationCommand(ContractModel):
    """The only Workbench-controlled fields accepted for a new evaluation."""

    contract_version: Literal["workbench-start-evaluation.v1"] = (
        "workbench-start-evaluation.v1"
    )
    provider_baseline_ref: OpaqueRef
    alert_ref: OpaqueRef
    alert_descriptor_digest: Sha256
    idempotency_key: str | None = Field(default=None, min_length=1, max_length=512)


@dataclass(frozen=True, slots=True)
class CatalogIdentity:
    source_instance_ref: UUID
    capability_snapshot_ref: UUID


@dataclass(frozen=True, slots=True)
class ProviderCatalogSnapshot:
    baseline: ProviderBaselineVersion
    alerts: tuple[ProviderAlertDescriptor, ...]


@dataclass(frozen=True, slots=True)
class ModelRuntimeConfiguration:
    provider: str
    model_id: str
    model_revision: str | None
    prompt_bundle_ref: str
    sampling_summary: dict[str, Any]
    invalid_reasons: tuple[EvaluationInvalidReason, ...] = ()

    @property
    def valid(self) -> bool:
        return not self.invalid_reasons


@dataclass(frozen=True, slots=True)
class EvaluationStartResult:
    evaluation: EvaluationRun
    subagent_thread_id: UUID
    dispatch_status: Literal["QUEUED", "INVALID"]
