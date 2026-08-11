"""AC-15: duplicate events and competing schedulers produce one business effect."""

from concurrent.futures import ThreadPoolExecutor

from invst.testing.system import TestSystem
from tests.integration.test_supervisor_dispatch import start_request


def test_duplicate_wakeup_and_concurrent_activation_are_deduplicated(system: TestSystem) -> None:
    started = system.supervisor.start_alert_tracing(start_request(system))
    system.scheduler.run_next_activation()
    barrier = system.query_worker.run_next_action()
    assert barrier is not None
    system.scheduler.enqueue_duplicate(barrier)

    with ThreadPoolExecutor(max_workers=2) as executor:
        results = list(executor.map(lambda _: system.scheduler.run_next_activation(), range(2)))

    assert sum(result is not None for result in results) == 1
    assert system.repository.count("invst_core.case_commit") == 2
    assert system.repository.count("invst_core.observed_fact") == 2
    assert system.repository.count("invst_core.case_outcome_effect") == 1
    assert system.repository.active_activation_count(started.case_id) == 0
