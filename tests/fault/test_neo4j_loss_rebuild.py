"""Neo4j can be erased and rebuilt from canonical PostgreSQL commits."""

from invst.projection import (
    ExactCommitGraphReader,
    InMemoryNeo4jProjection,
    ProjectionRebuilder,
    ProjectionWorker,
)
from tests.integration.test_projection_idempotency import completed_system


def test_projection_loss_falls_back_then_rebuilds_same_digest(system) -> None:
    started = completed_system(system)
    commit_id = system.repository.list_case_commits(started.case_id)[-1]
    projection = InMemoryNeo4jProjection()
    ProjectionWorker(system.repository, projection).run_next()
    reader = ExactCommitGraphReader(system.repository, projection)
    before = reader.read(started.case_id, commit_id)
    assert before.source == "neo4j_projection"

    projection.clear()
    fallback = reader.read(started.case_id, commit_id)
    assert fallback.source == "postgres_canonical"

    ProjectionRebuilder(system.repository, projection).rebuild_case(started.case_id)
    rebuilt = reader.read(started.case_id, commit_id)
    assert rebuilt.source == "neo4j_projection"
    assert rebuilt.graph_digest == before.graph_digest
