"""QueryWorker reserves before the call and settles actual usage afterward."""

from invst.domain.query import BudgetResource
from tests.integration.test_supervisor_dispatch import start_request


def test_query_worker_settles_case_budget_from_actual_receipt(system) -> None:
    started = system.supervisor.start_alert_tracing(start_request(system))
    system.scheduler.run_next_activation()

    system.query_worker.run_next_action(case_id=started.case_id)

    assert system.query_budget.consumed(started.case_id, BudgetResource.CALLS) == 1
    assert system.query_budget.consumed(started.case_id, BudgetResource.ROWS) == 2
    assert system.query_budget.consumed(started.case_id, BudgetResource.BYTES) > 0
    assert system.query_budget.consumed(started.case_id, BudgetResource.COST_UNITS) == 1
    attempt = system.repository.rows("invst_query.query_attempt")[0]
    assert attempt["actual_calls"] == 1
    assert attempt["actual_rows"] == 2
    assert attempt["actual_cost_units"] == 1
    journals = system.repository.rows("invst_query.raw_ingest_journal")
    assert len(journals) == 1
    assert journals[0]["state"] == "RECEIPT_LINKED"
    assert "internal_object_locator" not in str(journals[0])
