"""QueryWorker reserves before the call and settles actual usage afterward."""

from collections.abc import Mapping
from typing import Any, NoReturn

import pytest

from invst.domain.query import BudgetResource
from tests.integration.test_supervisor_dispatch import start_request


class _ForbiddenError(RuntimeError):
    status_code = 403


class _ForbiddenProvider:
    def execute(self, query_plan: Mapping[str, Any]) -> NoReturn:
        del query_plan
        raise _ForbiddenError("Provider returned 403 Forbidden")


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


def test_query_worker_403_blocks_case_without_offline_fallback(system) -> None:
    started = system.supervisor.start_alert_tracing(start_request(system))
    system.scheduler.run_next_activation()
    system.query_worker._mcp = _ForbiddenProvider()

    with pytest.raises(RuntimeError, match="403 Forbidden"):
        system.query_worker.run_next_action(case_id=started.case_id)

    case = system.repository.case_snapshot(started.case_id)
    action = system.repository.rows("invst_query.query_action")[0]
    attempt = system.repository.rows("invst_query.query_attempt")[0]
    dispatch = system.repository.rows("invst_agent.agent_dispatch")[0]
    assert case["lifecycle_status"] == "TERMINAL"
    assert case["investigation_result"] == "BLOCKED"
    assert case["terminal_reason_code"] == "PROVIDER_HTTP_403"
    assert action["state"] == "BLOCKED"
    assert action["error_code"] == "PROVIDER_HTTP_403"
    assert attempt["state"] == "FAILED"
    assert attempt["error_code"] == "PROVIDER_HTTP_403"
    assert dispatch["runtime_status"] == "FAILED"
    assert system.repository.receipts_for_case(started.case_id) == []
