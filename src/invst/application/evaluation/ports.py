"""Ports used by the evaluation application service."""

from collections.abc import Callable
from typing import Any, Protocol
from uuid import UUID

from invst.application.evaluation.models import (
    CatalogIdentity,
    EvaluationStartResult,
    ModelRuntimeConfiguration,
    ProviderCatalogSnapshot,
    StartEvaluationCommand,
)
from invst.contracts.autonomy import CaseEvent, EvaluationInvalidReason, EvaluationRun


class ProviderCatalogPort(Protocol):
    def read_catalog(self, identity: CatalogIdentity) -> ProviderCatalogSnapshot: ...


class EvaluationRepositoryPort(Protocol):
    def catalog_identity(self) -> CatalogIdentity: ...

    def save_catalog(self, catalog: ProviderCatalogSnapshot) -> None: ...

    def find_catalog_entry(
        self, command: StartEvaluationCommand
    ) -> ProviderCatalogSnapshot | None: ...

    def start_evaluation(
        self,
        *,
        command: StartEvaluationCommand,
        catalog: ProviderCatalogSnapshot,
        model: ModelRuntimeConfiguration,
        forced_invalid_reasons: tuple[EvaluationInvalidReason, ...],
    ) -> EvaluationStartResult: ...

    def get_evaluation(self, evaluation_run_id: UUID) -> EvaluationRun: ...

    def list_case_events(self, case_id: UUID, *, after: int, limit: int) -> list[CaseEvent]: ...

    def get_case_snapshot(self, case_id: UUID) -> dict[str, Any]: ...


ModelConfigurationLoader = Callable[[], ModelRuntimeConfiguration]
