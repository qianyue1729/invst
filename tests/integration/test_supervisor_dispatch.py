"""FR-20 / AC-14: Main Agent sees only an idempotent async facade."""

from datetime import UTC, datetime
from uuid import UUID

import pytest

from invst.app.supervisor import ReportNotReady
from invst.contracts.skills.planning import EntityType
from invst.contracts.tools import StartAlertTracingRequest
from invst.contracts.tools.supervisor import InitialEntityRef
from invst.testing.system import TestSystem


def start_request(system: TestSystem, alert_ref: str = "alert-001") -> StartAlertTracingRequest:
    return StartAlertTracingRequest(
        alert_external_ref=alert_ref,
        alert_source_instance_id=system.fixture.data_source_instance_id,
        allowed_time_start=datetime(2026, 8, 11, 0, 0, tzinfo=UTC),
        allowed_time_end=datetime(2026, 8, 11, 1, 0, tzinfo=UTC),
        initial_entities=[
            InitialEntityRef(
                entity_type=EntityType.HOST,
                canonical_value="host-b",
                source_ref="alert:host",
            )
        ],
        user_reason="Trace the initial entry path",
    )


def test_start_is_immediate_stable_and_idempotent(system: TestSystem) -> None:
    first = system.supervisor.start_alert_tracing(start_request(system))
    second = system.supervisor.start_alert_tracing(start_request(system))

    assert isinstance(first.task_id, UUID)
    assert first == second
    assert first.status == "QUEUED"
    assert system.repository.count("invst_core.case_record") == 1
    assert system.repository.count("invst_agent.agent_dispatch") == 1
    assert system.repository.count("invst_agent.wakeup_event") == 1


def test_check_list_and_report_always_read_canonical_state(system: TestSystem) -> None:
    started = system.supervisor.start_alert_tracing(start_request(system))

    status = system.supervisor.check_alert_tracing(started.task_id)
    assert status.case_id == started.case_id
    assert status.lifecycle_status == "CREATED"
    assert status.report_available is False
    assert system.supervisor.list_alert_tracing().items == [status]
    with pytest.raises(ReportNotReady):
        system.supervisor.get_alert_tracing_report(started.task_id)


def test_supervisor_public_surface_has_no_internal_mutation_or_raw_passthrough(
    system: TestSystem,
) -> None:
    public = {
        name
        for name in dir(system.supervisor)
        if not name.startswith("_") and callable(getattr(system.supervisor, name))
    }
    assert public == {
        "start_alert_tracing",
        "check_alert_tracing",
        "list_alert_tracing",
        "get_alert_tracing_report",
    }
