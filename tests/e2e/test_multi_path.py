"""AC-05: every path is qualified independently and valid alternatives survive ranking."""

from datetime import UTC, datetime, timedelta
from uuid import uuid4

from invst.domain.evidence import (
    ConclusionVerifier,
    EntryPath,
    ProofEntity,
    ProofFact,
    ProofRelation,
)


def test_two_cross_asset_entry_paths_remain_valid() -> None:
    case_id, deployment_id, receipt_id = uuid4(), uuid4(), uuid4()
    entity_ids = [uuid4() for _ in range(5)]
    entities = {
        entity_id: ProofEntity(entity_id, deployment_id, "HOST", f"entity-{index}")
        for index, entity_id in enumerate(entity_ids)
    }
    facts: dict = {}
    relations: dict = {}
    relation_ids: list = []
    for index, (source, target) in enumerate(
        (
            (entity_ids[0], entity_ids[1]),
            (entity_ids[1], entity_ids[4]),
            (entity_ids[0], entity_ids[2]),
            (entity_ids[2], entity_ids[4]),
        )
    ):
        fact_id, relation_id = uuid4(), uuid4()
        facts[fact_id] = ProofFact(
            fact_id,
            case_id,
            receipt_id,
            datetime(2026, 8, 11, tzinfo=UTC) + timedelta(minutes=index),
        )
        relations[relation_id] = ProofRelation(
            relation_id,
            case_id,
            source,
            target,
            "COMMUNICATED_WITH",
            fact_id,
        )
        relation_ids.append(relation_id)
    paths = (
        EntryPath((entity_ids[0], entity_ids[1], entity_ids[4]), tuple(relation_ids[:2])),
        EntryPath((entity_ids[0], entity_ids[2], entity_ids[4]), tuple(relation_ids[2:])),
    )
    results = ConclusionVerifier().verify_paths(
        case_id=case_id,
        deployment_id=deployment_id,
        paths=paths,
        entities=entities,
        relations=relations,
        facts=facts,
        receipt_ids={receipt_id},
    )
    assert [result.valid for result in results] == [True, True]
    assert len(results) == 2
