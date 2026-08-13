"""The application scheduler, not a demo loop, owns Deep Agent activation routing."""

from collections.abc import Mapping
from typing import Any

import psycopg
import pytest

from invst.adapters.postgres import PostgresCanonicalRepository, apply_migrations
from invst.app.activation_scheduler import ActivationScheduler, BoundaryCheckpointStore
from invst.app.activation_scheduler.scheduler import ActivationProgramResult
from invst.contracts.skills import ActivationFinal
from invst.testing.system import create_test_system
from invst.workers.query.fakes import FakeIntentCompiler
from tests.integration.test_supervisor_dispatch import start_request


class PlanningProgram:
    def __init__(self, repository: Any) -> None:
        self.repository = repository
        self.phases: list[str] = []

    def run(
        self, *, activation: Mapping[str, Any], case: Mapping[str, Any]
    ) -> ActivationProgramResult:
        self.phases.append(str(case["sop_phase"]))
        plan = FakeIntentCompiler().compile_entry_path(case)
        self.repository.plan_query(
            activation["activation_id"],
            plan,
            expected_state_version=case["state_version"],
        )
        return ActivationProgramResult(
            final=ActivationFinal.model_validate(
                {
                    "activation_id": activation["activation_id"],
                    "observed_state_version": case["state_version"],
                    "disposition": "YIELDED",
                    "reason_code": "WAITING_EXTERNAL",
                    "working_summary": {
                        "objective": "trace the alert",
                        "canonical_refs": [str(case["current_commit_id"])],
                    },
                }
            ),
            input_tokens=120,
            output_tokens=30,
        )


class NonRetryableFailureProgram:
    def run(
        self, *, activation: Mapping[str, Any], case: Mapping[str, Any]
    ) -> ActivationProgramResult:
        del activation, case
        raise PermissionError("provider authorization rejected")


def test_scheduler_routes_bootstrap_into_bounded_program_and_records_usage(system) -> None:
    started = system.supervisor.start_alert_tracing(start_request(system))
    program = PlanningProgram(system.repository)
    scheduler = ActivationScheduler(
        system.repository,
        None,
        BoundaryCheckpointStore(),
        program=program,
    )

    execution = scheduler.run_next_activation_with_result(case_id=started.case_id)

    assert execution is not None
    assert program.phases == ["PLANNING"]
    assert execution.output_phase == "QUERYING"
    activation = next(
        row
        for row in system.repository.rows("invst_agent.agent_activation")
        if row["activation_id"] == execution.activation_id
    )
    assert activation["usage_json"] == {
        "input_tokens": 120,
        "output_tokens": 30,
        "total_tokens": 150,
        "wall_time_ms": 0,
    }


def test_local_provider_can_audit_tokens_without_enforcing_a_token_total(
    postgres_dsn: str,
) -> None:
    repository = PostgresCanonicalRepository(
        postgres_dsn,
        enforce_token_budget=False,
    )
    system = create_test_system(repository)
    started = system.supervisor.start_alert_tracing(start_request(system))
    wakeup = repository.claim_next_wakeup("unbounded-local", case_id=started.case_id)
    assert wakeup is not None
    activation = next(
        item
        for item in repository.rows("invst_agent.agent_activation")
        if item["case_id"] == started.case_id
    )
    assert activation["budget_json"]["token_budget_enforced"] is False
    assert {item["resource"] for item in activation["budget_json"]["reservation_refs"]} == {
        "WALL_TIME_MS"
    }

    repository.record_activation_usage(
        activation["activation_id"],
        input_tokens=2_000_000,
        output_tokens=100_000,
        wall_time_ms=1,
    )
    stored = next(
        item
        for item in repository.rows("invst_agent.agent_activation")
        if item["activation_id"] == activation["activation_id"]
    )
    assert stored["usage_json"]["total_tokens"] == 2_100_000


def test_nonretryable_model_failure_closes_activation_and_case(system) -> None:
    started = system.supervisor.start_alert_tracing(start_request(system))
    scheduler = ActivationScheduler(
        system.repository,
        None,
        BoundaryCheckpointStore(),
        program=NonRetryableFailureProgram(),
    )

    with pytest.raises(PermissionError, match="authorization rejected"):
        scheduler.run_next_activation_with_result(case_id=started.case_id)

    activation = system.repository.rows("invst_agent.agent_activation")[0]
    case = system.repository.case_snapshot(started.case_id)
    assert activation["state"] == "FAILED"
    assert activation["error_scope"] == "CASE_SCOPED"
    assert activation["usage_json"]["total_tokens"] == 0
    assert system.repository.active_activation_count(started.case_id) == 0
    assert case["lifecycle_status"] == "TERMINAL"
    assert case["sop_phase"] == "TERMINAL"
    assert case["investigation_result"] == "BLOCKED"
    assert case["terminal_reason_code"] == "PermissionError"


def test_postgres_nonretryable_failure_releases_preexecution_budgets(
    postgres_dsn: str,
) -> None:
    with psycopg.connect(postgres_dsn, autocommit=True) as connection:
        for schema in (
            "invst_governance",
            "invst_projection",
            "invst_query",
            "invst_agent",
            "invst_asset",
            "invst_audit",
            "invst_core",
        ):
            connection.execute(f"DROP SCHEMA IF EXISTS {schema} CASCADE")
    apply_migrations(postgres_dsn)
    repository = PostgresCanonicalRepository(postgres_dsn)
    system = create_test_system(repository)
    started = system.supervisor.start_alert_tracing(start_request(system))
    scheduler = ActivationScheduler(
        repository,
        None,
        BoundaryCheckpointStore(),
        program=NonRetryableFailureProgram(),
    )

    with pytest.raises(PermissionError, match="authorization rejected"):
        scheduler.run_next_activation_with_result(case_id=started.case_id)

    activation = next(
        row
        for row in repository.rows("invst_agent.agent_activation")
        if row["case_id"] == started.case_id
    )
    reservation_ids = {
        str(item["reservation_id"]) for item in activation["budget_json"]["reservation_refs"]
    }
    reservations = [
        row
        for row in repository.rows("invst_query.budget_reservation")
        if str(row["reservation_id"]) in reservation_ids
    ]
    assert len(reservations) == 6
    assert {row["state"] for row in reservations} == {"SETTLED"}
    assert {row["actual_amount"] for row in reservations} == {0}
