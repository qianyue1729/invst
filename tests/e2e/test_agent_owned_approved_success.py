"""AC-01: approved asset tracer bullet across two assets."""

from invst.testing.system import TestSystem
from tests.integration.test_supervisor_dispatch import start_request


def test_agent_owned_approved_asset_success(system: TestSystem) -> None:
    started = system.supervisor.start_alert_tracing(start_request(system))
    assert started.status == "QUEUED"

    system.run_until_terminal(started.task_id)
    report = system.supervisor.get_alert_tracing_report(started.task_id)

    assert report.result == "SUCCEEDED"
    assert [node.display_value for node in report.main_path.entities] == [
        "203.0.113.9",
        "host-a",
        "host-b",
    ]
    assert len(report.main_path.relations) == 2
    assert len(report.fact_refs) == 2
    assert len(report.receipt_refs) == 1
    assert report.strategy_version_ref == system.fixture.strategy_version_ref
    assert report.asset_bundle_version_id == system.fixture.asset_bundle_version_id
    assert report.external_action_status == "ESCALATED"
    assert system.alert_adapter.escalation_count == 1
