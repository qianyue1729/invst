"""Projection lag and outage never hide canonical graph evidence."""

from invst.projection import ExactCommitGraphReader, InMemoryNeo4jProjection, ProjectionWorker
from tests.integration.test_projection_idempotency import completed_system


def test_lag_and_outage_fall_back_to_postgres(system) -> None:
    started = completed_system(system)
    commit_id = system.repository.list_case_commits(started.case_id)[-1]
    projection = InMemoryNeo4jProjection()
    reader = ExactCommitGraphReader(system.repository, projection)

    lagged = reader.read(started.case_id, commit_id)
    assert lagged.source == "postgres_canonical"
    assert len(lagged.facts) == 2

    ProjectionWorker(system.repository, projection).run_next()
    projection.available = False
    unavailable = reader.read(started.case_id, commit_id)
    assert unavailable.source == "postgres_canonical"
    assert unavailable.graph_digest == lagged.graph_digest
