"""A newer projection can still answer an older exact commit."""

from invst.contracts.projection import CanonicalGraphSnapshot
from invst.projection import ExactCommitGraphReader, InMemoryNeo4jProjection, ProjectionWorker
from tests.integration.test_projection_idempotency import completed_system


def test_exact_old_commit_uses_valid_from_sequence(system) -> None:
    started = completed_system(system)
    commits = system.repository.list_case_commits(started.case_id)
    bootstrap_commit, evidence_commit = commits
    projection = InMemoryNeo4jProjection()
    ProjectionWorker(system.repository, projection).run_next()
    projection.merge(
        CanonicalGraphSnapshot.model_validate(
            system.repository.canonical_graph_at_commit(started.case_id, bootstrap_commit)
        )
    )
    reader = ExactCommitGraphReader(system.repository, projection)

    old = reader.read(started.case_id, bootstrap_commit)
    current = reader.read(started.case_id, evidence_commit)

    assert old.source == "neo4j_projection"
    assert old.commit_seq == 0
    assert old.entities == [] and old.facts == [] and old.relations == []
    assert current.source == "neo4j_projection"
    assert len(current.entities) == 3
