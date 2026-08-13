"""Use cases shared by the Workbench and future Supervisor provider entry."""

from uuid import UUID

from invst.application.evaluation.models import (
    EvaluationStartResult,
    ProviderCatalogSnapshot,
    StartEvaluationCommand,
)
from invst.application.evaluation.ports import (
    EvaluationRepositoryPort,
    ModelConfigurationLoader,
    ProviderCatalogPort,
)
from invst.contracts.autonomy import CaseEvent, EvaluationInvalidReason, EvaluationRun


class EvaluationError(RuntimeError):
    code = "EVALUATION_ERROR"


class ProviderCatalogUnavailable(EvaluationError):
    code = "PROVIDER_CATALOG_UNAVAILABLE"


class CatalogStale(EvaluationError):
    code = "CATALOG_STALE"


class EvaluationNotFound(EvaluationError):
    code = "EVALUATION_NOT_FOUND"


class EventCursorError(EvaluationError):
    code = "EVENT_CURSOR_INVALID"


class EvaluationService:
    def __init__(
        self,
        repository: EvaluationRepositoryPort,
        catalog: ProviderCatalogPort,
        model_configuration: ModelConfigurationLoader,
    ) -> None:
        self._repository = repository
        self._catalog = catalog
        self._model_configuration = model_configuration

    def list_alerts(self) -> ProviderCatalogSnapshot:
        try:
            identity = self._repository.catalog_identity()
            catalog = self._catalog.read_catalog(identity)
            self._repository.save_catalog(catalog)
            return catalog
        except (CatalogStale, ProviderCatalogUnavailable):
            raise
        except Exception as error:
            raise ProviderCatalogUnavailable(str(error)) from error

    def start_evaluation(self, command: StartEvaluationCommand) -> EvaluationStartResult:
        provider_invalid: tuple[EvaluationInvalidReason, ...] = ()
        try:
            current = self.list_alerts()
        except ProviderCatalogUnavailable:
            current = self._repository.find_catalog_entry(command)
            if current is None:
                raise
            provider_invalid = (EvaluationInvalidReason.BASELINE_UNAVAILABLE,)

        selected = self._select_exact(current, command)
        model = self._model_configuration()
        return self._repository.start_evaluation(
            command=command,
            catalog=ProviderCatalogSnapshot(current.baseline, (selected,)),
            model=model,
            forced_invalid_reasons=provider_invalid,
        )

    @staticmethod
    def _select_exact(catalog: ProviderCatalogSnapshot, command: StartEvaluationCommand):
        if catalog.baseline.provider_baseline_ref != command.provider_baseline_ref:
            raise CatalogStale("provider baseline no longer matches the requested catalog")
        if catalog.baseline.status.value != "DEPLOYED":
            raise CatalogStale("provider baseline is not deployed")
        for descriptor in catalog.alerts:
            if descriptor.alert_ref != command.alert_ref:
                continue
            if descriptor.descriptor_digest != command.alert_descriptor_digest:
                raise CatalogStale("alert descriptor digest changed")
            if descriptor.provider_baseline_ref != command.provider_baseline_ref:
                raise CatalogStale("alert descriptor belongs to another baseline")
            return descriptor
        raise CatalogStale("alert is absent from the current provider catalog")

    def get_evaluation(self, evaluation_run_id: UUID) -> EvaluationRun:
        return self._repository.get_evaluation(evaluation_run_id)

    def list_case_events(self, case_id: UUID, *, after: int) -> list[CaseEvent]:
        if after < 0:
            raise EventCursorError("event cursor must be non-negative")
        return self._repository.list_case_events(case_id, after=after, limit=100)

    def get_case_snapshot(self, case_id: UUID) -> dict[str, object]:
        return self._repository.get_case_snapshot(case_id)
