"""Neo4j-shaped idempotent projection with canonical PostgreSQL fallback."""

from copy import deepcopy
from threading import RLock
from typing import Any
from uuid import UUID

from invst.application.ids import canonical_digest
from invst.application.ports import CanonicalRepository
from invst.contracts.projection import CanonicalGraphSnapshot, EvidenceSubgraphResult


class ProjectionUnavailable(ConnectionError):
    pass


class InMemoryNeo4jProjection:
    """Deterministic test adapter preserving valid-from commit sequence semantics."""

    def __init__(self) -> None:
        self._cases: dict[UUID, dict[str, dict[str, dict[str, Any]]]] = {}
        self._commits: dict[tuple[UUID, UUID], int] = {}
        self._lock = RLock()
        self.available = True

    def merge(self, snapshot: CanonicalGraphSnapshot) -> None:
        if not self.available:
            raise ProjectionUnavailable("Neo4j projection is unavailable")
        with self._lock:
            key = (snapshot.case_id, snapshot.commit_id)
            if key in self._commits:
                return
            case = self._cases.setdefault(
                snapshot.case_id, {"entities": {}, "facts": {}, "relations": {}}
            )
            for collection, id_key in (
                ("entities", "entity_id"),
                ("facts", "fact_id"),
                ("relations", "relation_id"),
            ):
                for item in getattr(snapshot, collection):
                    item_id = str(item[id_key])
                    existing = case[collection].get(item_id)
                    if existing is None:
                        case[collection][item_id] = {
                            **deepcopy(item),
                            "valid_from_seq": snapshot.commit_seq,
                        }
                    elif {k: v for k, v in existing.items() if k != "valid_from_seq"} != item:
                        raise ValueError(
                            f"projection identity collision for {collection}/{item_id}"
                        )
            self._commits[key] = snapshot.commit_seq

    def read(
        self, case_id: UUID, commit_id: UUID, commit_seq: int
    ) -> CanonicalGraphSnapshot | None:
        if not self.available:
            raise ProjectionUnavailable("Neo4j projection is unavailable")
        with self._lock:
            if (case_id, commit_id) not in self._commits:
                return None
            case = self._cases.get(case_id)
            if case is None:
                return None
            collections = {
                name: [
                    {key: value for key, value in item.items() if key != "valid_from_seq"}
                    for item in values.values()
                    if int(item["valid_from_seq"]) <= commit_seq
                ]
                for name, values in case.items()
            }
            for values in collections.values():
                values.sort(key=lambda item: canonical_digest(item))
            digest = canonical_digest(collections)
            return CanonicalGraphSnapshot(
                case_id=case_id,
                commit_id=commit_id,
                commit_seq=commit_seq,
                entities=collections["entities"],
                facts=collections["facts"],
                relations=collections["relations"],
                graph_digest=digest,
            )

    def clear(self) -> None:
        with self._lock:
            self._cases.clear()
            self._commits.clear()


class ProjectionWorker:
    def __init__(
        self,
        repository: CanonicalRepository,
        projection: InMemoryNeo4jProjection,
        *,
        owner: str = "projection-worker-1",
    ) -> None:
        self._repository = repository
        self._projection = projection
        self._owner = owner

    def run_next(self) -> UUID | None:
        outbox = self._repository.claim_projection(self._owner)
        if outbox is None:
            return None
        snapshot = CanonicalGraphSnapshot.model_validate(
            self._repository.canonical_graph_at_commit(
                outbox["case_id"], outbox["commit_id"]
            )
        )
        self._projection.merge(snapshot)
        self._repository.complete_projection(outbox["outbox_id"])
        return snapshot.commit_id


class ExactCommitGraphReader:
    def __init__(
        self,
        repository: CanonicalRepository,
        projection: InMemoryNeo4jProjection,
    ) -> None:
        self._repository = repository
        self._projection = projection

    def read(self, case_id: UUID, commit_id: UUID) -> EvidenceSubgraphResult:
        canonical = CanonicalGraphSnapshot.model_validate(
            self._repository.canonical_graph_at_commit(case_id, commit_id)
        )
        if self._repository.projection_watermark(case_id) >= canonical.commit_seq:
            try:
                projected = self._projection.read(case_id, commit_id, canonical.commit_seq)
            except ProjectionUnavailable:
                projected = None
            if projected is not None and projected.graph_digest == canonical.graph_digest:
                return EvidenceSubgraphResult(
                    **projected.model_dump(exclude={"contract_version"}),
                    source="neo4j_projection",
                )
        return EvidenceSubgraphResult(
            **canonical.model_dump(exclude={"contract_version"}),
            source="postgres_canonical",
        )


class ProjectionRebuilder:
    def __init__(
        self,
        repository: CanonicalRepository,
        projection: InMemoryNeo4jProjection,
    ) -> None:
        self._repository = repository
        self._projection = projection

    def rebuild_case(self, case_id: UUID) -> None:
        self._projection.clear()
        for commit_id in self._repository.list_case_commits(case_id):
            snapshot = CanonicalGraphSnapshot.model_validate(
                self._repository.canonical_graph_at_commit(case_id, commit_id)
            )
            self._projection.merge(snapshot)
