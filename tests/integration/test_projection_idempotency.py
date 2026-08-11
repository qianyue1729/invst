"""Projection replay is idempotent and advances a contiguous watermark."""

import os

import psycopg
import pytest

from invst.adapters.postgres import PostgresCanonicalRepository, apply_migrations
from invst.contracts.projection import CanonicalGraphSnapshot
from invst.projection import InMemoryNeo4jProjection, ProjectionWorker
from invst.testing.system import create_test_system
from tests.integration.test_supervisor_dispatch import start_request


def completed_system(system):
    started = system.supervisor.start_alert_tracing(start_request(system))
    system.run_until_terminal(started.task_id)
    return started


def test_replaying_same_commit_does_not_duplicate_graph(system) -> None:
    started = completed_system(system)
    projection = InMemoryNeo4jProjection()
    worker = ProjectionWorker(system.repository, projection)

    commit_id = worker.run_next()
    assert commit_id is not None
    snapshot = CanonicalGraphSnapshot.model_validate(
        system.repository.canonical_graph_at_commit(started.case_id, commit_id)
    )
    projection.merge(snapshot)
    first = projection.read(started.case_id, commit_id, snapshot.commit_seq)
    projection.merge(snapshot)
    second = projection.read(started.case_id, commit_id, snapshot.commit_seq)

    assert first == second
    assert second is not None
    assert len(second.entities) == 3
    assert len(second.relations) == 2
    assert system.repository.projection_watermark(started.case_id) == 1
    assert worker.run_next() is None


def test_postgres_projection_worker_when_configured() -> None:
    dsn = os.getenv("INVST_TEST_POSTGRES_DSN")
    if not dsn:
        pytest.skip("INVST_TEST_POSTGRES_DSN is not configured")
    with psycopg.connect(dsn, autocommit=True) as connection:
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
    apply_migrations(dsn)
    system = create_test_system(PostgresCanonicalRepository(dsn))
    started = completed_system(system)
    projection = InMemoryNeo4jProjection()

    commit_id = ProjectionWorker(system.repository, projection).run_next()

    assert commit_id is not None
    assert system.repository.projection_watermark(started.case_id) == 1
    snapshot = projection.read(started.case_id, commit_id, 1)
    assert snapshot is not None
    assert len(snapshot.facts) == 2
