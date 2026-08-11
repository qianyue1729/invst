"""Run the T-002 tracer bullet against real PostgreSQL when a DSN is available."""

import os

import psycopg
import pytest

from invst.adapters.postgres import PostgresCanonicalRepository, apply_migrations
from invst.app.activation_scheduler import CheckpointWriteFault
from invst.testing.system import TestSystem, create_test_system
from tests.integration.test_supervisor_dispatch import start_request

TEST_DSN = os.getenv("INVST_TEST_POSTGRES_DSN")


@pytest.fixture
def postgres_system() -> TestSystem:
    if not TEST_DSN:
        pytest.skip("INVST_TEST_POSTGRES_DSN is not configured")
    with psycopg.connect(TEST_DSN, autocommit=True) as connection:
        connection.execute("DROP SCHEMA IF EXISTS invst_projection CASCADE")
        connection.execute("DROP SCHEMA IF EXISTS invst_query CASCADE")
        connection.execute("DROP SCHEMA IF EXISTS invst_agent CASCADE")
        connection.execute("DROP SCHEMA IF EXISTS invst_asset CASCADE")
        connection.execute("DROP SCHEMA IF EXISTS invst_audit CASCADE")
        connection.execute("DROP SCHEMA IF EXISTS invst_core CASCADE")
    apply_migrations(TEST_DSN)
    apply_migrations(TEST_DSN)
    return create_test_system(PostgresCanonicalRepository(TEST_DSN))


def test_postgres_migration_and_approved_asset_tracer_bullet(
    postgres_system: TestSystem,
) -> None:
    started = postgres_system.supervisor.start_alert_tracing(start_request(postgres_system))
    postgres_system.run_until_terminal(started.task_id)
    report = postgres_system.supervisor.get_alert_tracing_report(started.task_id)

    assert report.result == "SUCCEEDED"
    assert postgres_system.repository.count("invst_core.case_commit") == 2
    assert postgres_system.repository.count("invst_core.observed_fact") == 2
    assert postgres_system.repository.count("invst_core.case_outcome_effect") == 1


def test_postgres_checkpoint_window_is_idempotent(postgres_system: TestSystem) -> None:
    started = postgres_system.supervisor.start_alert_tracing(start_request(postgres_system))
    postgres_system.scheduler.run_next_activation()
    postgres_system.query_worker.run_next_action()
    postgres_system.checkpoints.fail_next_save = True
    with pytest.raises(CheckpointWriteFault):
        postgres_system.scheduler.run_next_activation()

    postgres_system.scheduler.enqueue_recovery(started.case_id)
    postgres_system.scheduler.run_next_activation()

    assert postgres_system.repository.count("invst_core.case_commit") == 2
    assert postgres_system.repository.count("invst_core.observed_fact") == 2
    assert postgres_system.repository.count("invst_core.case_outcome_effect") == 1


def test_postgres_duplicate_barrier_is_deduplicated(postgres_system: TestSystem) -> None:
    started = postgres_system.supervisor.start_alert_tracing(start_request(postgres_system))
    postgres_system.scheduler.run_next_activation()
    barrier = postgres_system.query_worker.run_next_action()
    assert barrier is not None
    postgres_system.scheduler.enqueue_duplicate(barrier)
    postgres_system.scheduler.run_next_activation()
    postgres_system.scheduler.run_next_activation()

    assert postgres_system.repository.count("invst_core.case_commit") == 2
    assert postgres_system.repository.count("invst_core.case_outcome_effect") == 1
    assert postgres_system.repository.active_activation_count(started.case_id) == 0
