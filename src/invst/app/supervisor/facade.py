"""The only Main Agent-visible application facade."""

from uuid import UUID

from invst.application.ports import CanonicalRepository
from invst.contracts.enums import ErrorScope
from invst.contracts.tools import (
    AlertTracingReport,
    StartAlertTracingRequest,
    StartAlertTracingResult,
    TaskListResult,
    TaskStatus,
)
from invst.domain.failure import DomainFailure


class ReportNotReady(DomainFailure):
    def __init__(self) -> None:
        super().__init__(
            ErrorScope.ACTION_LOCAL,
            "REPORT_NOT_READY",
            "The canonical report is not ready",
        )


class SupervisorFacade:
    def __init__(
        self,
        repository: CanonicalRepository,
        *,
        deployment_id: UUID,
        main_thread_id: str,
    ) -> None:
        self._repository = repository
        self._deployment_id = deployment_id
        self._main_thread_id = main_thread_id

    def start_alert_tracing(self, request: StartAlertTracingRequest) -> StartAlertTracingResult:
        return self._repository.bootstrap_approved_case(
            deployment_id=self._deployment_id,
            main_thread_id=self._main_thread_id,
            request=request,
        )

    def check_alert_tracing(self, task_id: UUID) -> TaskStatus:
        return self._repository.task_status(task_id)

    def list_alert_tracing(self) -> TaskListResult:
        return self._repository.list_tasks()

    def get_alert_tracing_report(self, task_id: UUID) -> AlertTracingReport:
        report = self._repository.report(task_id)
        if report is None:
            raise ReportNotReady()
        return report
