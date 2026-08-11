"""Evidence-review output and raw binding contracts."""

from enum import StrEnum
from typing import Literal
from uuid import UUID

from pydantic import Field, JsonValue, model_validator

from invst.contracts.base import BoundedStr, ContractModel, NonEmptyStr, OpaqueRef, Sha256
from invst.contracts.enums import AssetMode
from invst.contracts.skills.adaptation import Confidence
from invst.contracts.skills.planning import EntityType


class FactType(StrEnum):
    PROCESS_EVENT = "PROCESS_EVENT"
    AUTH_EVENT = "AUTH_EVENT"
    FILE_EVENT = "FILE_EVENT"
    NETWORK_EVENT = "NETWORK_EVENT"
    DNS_EVENT = "DNS_EVENT"
    EMAIL_EVENT = "EMAIL_EVENT"
    CLOUD_AUDIT_EVENT = "CLOUD_AUDIT_EVENT"
    OTHER_OBSERVED_EVENT = "OTHER_OBSERVED_EVENT"


class EntityRole(StrEnum):
    SUBJECT = "SUBJECT"
    OBJECT = "OBJECT"
    SOURCE = "SOURCE"
    DESTINATION = "DESTINATION"
    ACTOR = "ACTOR"
    ASSET = "ASSET"


class ObservedRelationType(StrEnum):
    OBSERVED_ON = "OBSERVED_ON"
    AUTHENTICATED_AS = "AUTHENTICATED_AS"
    CREATED = "CREATED"
    WROTE = "WROTE"
    EXECUTED_ON = "EXECUTED_ON"
    RESOLVED_TO = "RESOLVED_TO"
    COMMUNICATED_WITH = "COMMUNICATED_WITH"
    SENT_TO = "SENT_TO"
    RECEIVED_FROM = "RECEIVED_FROM"


class RawBinding(ContractModel):
    receipt_id: UUID
    record_selector: OpaqueRef
    field_path: NonEmptyStr
    raw_value_digest: Sha256


class BoundEntity(ContractModel):
    role: EntityRole
    entity_type: EntityType
    canonical_value: NonEmptyStr
    bindings: list[RawBinding] = Field(min_length=1, max_length=20)


class BoundAttribute(ContractModel):
    name: NonEmptyStr
    value: JsonValue
    bindings: list[RawBinding] = Field(min_length=1, max_length=20)


class ObservedRelation(ContractModel):
    relation_type: ObservedRelationType
    from_entity_index: int = Field(ge=0)
    to_entity_index: int = Field(ge=0)
    relation_basis: Literal["DIRECT_RECORD"] = "DIRECT_RECORD"
    bindings: list[RawBinding] = Field(min_length=1, max_length=20)


class CandidateAssetSource(ContractModel):
    mode: AssetMode
    asset_ref: OpaqueRef
    digest_or_version: NonEmptyStr


class ObservationCandidate(ContractModel):
    candidate_ref: OpaqueRef
    fact_type: FactType
    event_time: str
    event_time_binding: RawBinding
    entities: list[BoundEntity] = Field(min_length=1, max_length=100)
    attributes: list[BoundAttribute] = Field(default_factory=list, max_length=100)
    observed_relations: list[ObservedRelation] = Field(default_factory=list, max_length=100)
    candidate_asset_source: CandidateAssetSource
    normalization_note: BoundedStr

    @model_validator(mode="after")
    def relation_indexes_must_exist(self) -> "ObservationCandidate":
        for relation in self.observed_relations:
            if relation.from_entity_index >= len(self.entities):
                raise ValueError("relation from_entity_index is out of range")
            if relation.to_entity_index >= len(self.entities):
                raise ValueError("relation to_entity_index is out of range")
        return self


class ExternalClaimCandidate(ContractModel):
    claim_type: Literal["PLATFORM_VERDICT", "RISK_SCORE", "ALERT_CLASSIFICATION"]
    value: JsonValue
    binding: RawBinding


class SemanticInference(ContractModel):
    inference_type: Literal[
        "BEHAVIOR_INTERPRETATION", "POSSIBLE_CAUSAL_LINK", "ENTITY_ALIAS", "OTHER"
    ]
    statement: BoundedStr
    supporting_raw_bindings: list[RawBinding] = Field(default_factory=list, max_length=100)
    suggested_gap: BoundedStr
    confidence: Confidence


class SkippedRecord(ContractModel):
    selector: OpaqueRef
    reason: BoundedStr


class ReviewCoverage(ContractModel):
    reviewed_record_selectors: list[OpaqueRef] = Field(default_factory=list, max_length=1000)
    skipped: list[SkippedRecord] = Field(default_factory=list, max_length=1000)


class EvidenceReviewOutput(ContractModel):
    contract_version: Literal["evidence-review-output.v1"] = "evidence-review-output.v1"
    receipt_refs: list[UUID] = Field(min_length=1, max_length=100)
    observation_candidates: list[ObservationCandidate] = Field(
        default_factory=list, max_length=1000
    )
    external_claim_candidates: list[ExternalClaimCandidate] = Field(
        default_factory=list, max_length=1000
    )
    semantic_inferences: list[SemanticInference] = Field(default_factory=list, max_length=1000)
    coverage: ReviewCoverage
