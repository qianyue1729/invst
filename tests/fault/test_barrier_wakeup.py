"""A frozen round barrier creates one state-versioned recovery event."""

from tests.integration.test_supervisor_dispatch import start_request


def test_barrier_advances_to_reviewing_and_deduplicates_wakeup(system) -> None:
    started = system.supervisor.start_alert_tracing(start_request(system))
    system.scheduler.run_next_activation()
    querying = system.repository.case_snapshot(started.case_id)
    assert querying["sop_phase"] == "QUERYING"
    barrier = system.query_worker.run_next_action()
    assert barrier is not None

    reviewing = system.repository.case_snapshot(started.case_id)
    assert reviewing["sop_phase"] == "REVIEWING"
    assert reviewing["state_version"] == querying["state_version"] + 1
    system.scheduler.enqueue_duplicate(barrier)
    assert system.repository.count("invst_agent.wakeup_event") == 2
