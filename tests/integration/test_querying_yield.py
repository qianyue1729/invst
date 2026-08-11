"""QUERYING is a model-free wait and only a durable barrier resumes work."""

from tests.integration.test_supervisor_dispatch import start_request


def test_querying_has_no_polling_activation(system) -> None:
    started = system.supervisor.start_alert_tracing(start_request(system))
    system.scheduler.run_next_activation()

    assert system.repository.case_snapshot(started.case_id)["sop_phase"] == "QUERYING"
    assert system.scheduler.run_next_activation() is None
    assert system.repository.active_activation_count(started.case_id) == 0

    system.query_worker.run_next_action()
    activation_id = system.scheduler.run_next_activation()
    assert activation_id is not None
    activation = next(
        row
        for row in system.repository.rows("invst_agent.agent_activation")
        if row["activation_id"] == activation_id
    )
    assert activation["input_phase"] == "REVIEWING"
