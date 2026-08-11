"""At-least-once QueryAction lease behavior."""

import os

import psycopg
import pytest

from invst.adapters.postgres import (
    MemoryCanonicalRepository,
    PostgresCanonicalRepository,
    apply_migrations,
)
from invst.testing.system import create_test_system
from tests.integration.test_supervisor_dispatch import start_request


def _ready_repository(*, lease_seconds: int):
    repository = MemoryCanonicalRepository(lease_seconds=lease_seconds)
    system = create_test_system(repository)
    started = system.supervisor.start_alert_tracing(start_request(system))
    system.scheduler.run_next_activation()
    return system, started


def _ready_postgres_repository(*, lease_seconds: int):
    dsn = os.getenv("INVST_TEST_POSTGRES_DSN")
    if not dsn:
        pytest.skip("INVST_TEST_POSTGRES_DSN is not configured")
    with psycopg.connect(dsn, autocommit=True) as connection:
        schemas = (
            "invst_projection",
            "invst_query",
            "invst_agent",
            "invst_asset",
            "invst_audit",
            "invst_core",
        )
        for schema in schemas:
            connection.execute(f"DROP SCHEMA IF EXISTS {schema} CASCADE")
    apply_migrations(dsn)
    repository = PostgresCanonicalRepository(dsn, lease_seconds=lease_seconds)
    system = create_test_system(repository)
    started = system.supervisor.start_alert_tracing(start_request(system))
    system.scheduler.run_next_activation()
    return system, started


def test_valid_lease_cannot_be_claimed_twice() -> None:
    system, _ = _ready_repository(lease_seconds=60)
    first = system.repository.claim_next_action("worker-1")

    assert first is not None
    assert system.repository.claim_next_action("worker-2") is None
    assert system.repository.count("invst_query.query_attempt") == 1


def test_expired_lease_creates_new_attempt_and_preserves_unknown_old_attempt() -> None:
    system, _ = _ready_repository(lease_seconds=0)
    first = system.repository.claim_next_action("worker-1")
    second = system.repository.claim_next_action("worker-2")

    assert first is not None and second is not None
    assert isinstance(system.repository, MemoryCanonicalRepository)
    assert first["attempt_id"] != second["attempt_id"]
    attempts = sorted(
        system.repository.rows("invst_query.query_attempt"), key=lambda row: row["attempt_no"]
    )
    assert [row["state"] for row in attempts] == ["UNKNOWN", "CALLING"]


def test_postgres_expired_lease_is_recovered_when_configured() -> None:
    system, _ = _ready_postgres_repository(lease_seconds=0)
    first = system.repository.claim_next_action("worker-1")
    second = system.repository.claim_next_action("worker-2")

    assert first is not None and second is not None
    attempts = sorted(
        system.repository.rows("invst_query.query_attempt"),
        key=lambda row: row["attempt_no"],
    )
    assert [row["state"] for row in attempts] == ["UNKNOWN", "CALLING"]
