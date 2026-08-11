"""FR-02 / AC-08: review admission and graph commit are one canonical effect."""

from invst.testing.system import TestSystem
from tests.integration.test_supervisor_dispatch import start_request


def test_round_commit_writes_tree_graph_facts_and_outbox_atomically(system: TestSystem) -> None:
    started = system.supervisor.start_alert_tracing(start_request(system))
    system.scheduler.run_next_activation()
    system.query_worker.run_next_action()
    system.scheduler.run_next_activation()

    case = system.repository.case_snapshot(started.case_id)
    assert case["current_commit_seq"] == 1
    assert system.repository.count("invst_core.case_commit") == 2
    assert system.repository.count("invst_core.investigation_tree_version") == 2
    assert system.repository.count("invst_core.evidence_graph_version") == 2
    assert system.repository.count("invst_core.observed_fact") == 2
    assert system.repository.count("invst_core.evidence_relation") == 2
    assert system.repository.count("invst_projection.graph_projection_outbox") == 1
