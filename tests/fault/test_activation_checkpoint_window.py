"""AC-10: a checkpoint failure after business commit never duplicates facts or effects."""

import pytest

from invst.app.activation_scheduler import CheckpointWriteFault
from invst.testing.system import TestSystem
from tests.integration.test_supervisor_dispatch import start_request


def test_commit_then_checkpoint_failure_recovers_from_canonical_state(system: TestSystem) -> None:
    started = system.supervisor.start_alert_tracing(start_request(system))
    system.scheduler.run_next_activation()
    system.query_worker.run_next_action()
    system.checkpoints.fail_next_save = True

    with pytest.raises(CheckpointWriteFault):
        system.scheduler.run_next_activation()

    system.scheduler.enqueue_recovery(started.case_id)
    system.scheduler.run_next_activation()

    assert system.repository.count("invst_core.case_commit") == 2
    assert system.repository.count("invst_core.observed_fact") == 2
    assert system.repository.count("invst_core.case_outcome_effect") == 1
    assert system.alert_adapter.escalation_count == 1
    assert system.supervisor.get_alert_tracing_report(started.task_id).result == "SUCCEEDED"
