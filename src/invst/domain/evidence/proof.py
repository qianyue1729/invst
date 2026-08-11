"""Deterministic path qualification over canonical ObservedFact relations."""

from dataclasses import dataclass
from datetime import datetime
from uuid import UUID


@dataclass(frozen=True, slots=True)
class ProofEntity:
    entity_id: UUID
    deployment_id: UUID
    entity_type: str
    display_value: str


@dataclass(frozen=True, slots=True)
class ProofFact:
    fact_id: UUID
    case_id: UUID
    receipt_id: UUID
    event_time: datetime


@dataclass(frozen=True, slots=True)
class ProofRelation:
    relation_id: UUID
    case_id: UUID
    from_entity_id: UUID
    to_entity_id: UUID
    relation_type: str
    support_fact_id: UUID


@dataclass(frozen=True, slots=True)
class EntryPath:
    entity_ids: tuple[UUID, ...]
    relation_ids: tuple[UUID, ...]


@dataclass(frozen=True, slots=True)
class VerificationResult:
    valid: bool
    failure_codes: tuple[str, ...]
    observed_fact_ids: tuple[UUID, ...]
    receipt_ids: tuple[UUID, ...]


class ConclusionVerifier:
    """Verify identity, connectivity, time ordering and Receipt provenance."""

    def verify(
        self,
        *,
        case_id: UUID,
        deployment_id: UUID,
        path: EntryPath,
        entities: dict[UUID, ProofEntity],
        relations: dict[UUID, ProofRelation],
        facts: dict[UUID, ProofFact],
        receipt_ids: set[UUID],
        minimum_relation_count: int = 2,
    ) -> VerificationResult:
        failures: list[str] = []
        if len(path.entity_ids) != len(path.relation_ids) + 1:
            failures.append("PATH_DISCONNECTED")
        if len(path.relation_ids) < minimum_relation_count:
            failures.append("POLICY_MINIMUM_NOT_MET")

        observed_fact_ids: list[UUID] = []
        proven_receipts: list[UUID] = []
        ordered_times: list[datetime] = []
        for index, entity_id in enumerate(path.entity_ids):
            entity = entities.get(entity_id)
            if entity is None:
                failures.append("REFERENCE_NOT_FOUND")
            elif entity.deployment_id != deployment_id:
                failures.append("SCOPE_MISMATCH")
            if index >= len(path.relation_ids):
                continue
            relation = relations.get(path.relation_ids[index])
            if relation is None:
                failures.append("REFERENCE_NOT_FOUND")
                continue
            if relation.case_id != case_id:
                failures.append("SCOPE_MISMATCH")
            if (
                relation.from_entity_id != entity_id
                or relation.to_entity_id != path.entity_ids[index + 1]
            ):
                failures.append("PATH_DISCONNECTED")
            fact = facts.get(relation.support_fact_id)
            if fact is None or fact.case_id != case_id:
                failures.append("NON_OBSERVED_FACT_USED")
                continue
            if fact.receipt_id not in receipt_ids:
                failures.append("RECEIPT_PROVENANCE_MISSING")
            observed_fact_ids.append(fact.fact_id)
            proven_receipts.append(fact.receipt_id)
            ordered_times.append(fact.event_time)

        if ordered_times != sorted(ordered_times):
            failures.append("TIME_ORDER_INVALID")
        unique_failures = tuple(dict.fromkeys(failures))
        return VerificationResult(
            valid=not unique_failures,
            failure_codes=unique_failures,
            observed_fact_ids=tuple(observed_fact_ids),
            receipt_ids=tuple(dict.fromkeys(proven_receipts)),
        )

    def verify_paths(
        self,
        *,
        case_id: UUID,
        deployment_id: UUID,
        paths: tuple[EntryPath, ...],
        entities: dict[UUID, ProofEntity],
        relations: dict[UUID, ProofRelation],
        facts: dict[UUID, ProofFact],
        receipt_ids: set[UUID],
        minimum_relation_count: int = 2,
    ) -> tuple[VerificationResult, ...]:
        return tuple(
            self.verify(
                case_id=case_id,
                deployment_id=deployment_id,
                path=path,
                entities=entities,
                relations=relations,
                facts=facts,
                receipt_ids=receipt_ids,
                minimum_relation_count=minimum_relation_count,
            )
            for path in paths
        )
