"""Exact-commit evidence graph projection contracts."""

from typing import Literal
from uuid import UUID

from pydantic import Field, JsonValue

from invst.contracts.base import ContractModel, Sha256


class CanonicalGraphSnapshot(ContractModel):
    contract_version: Literal["canonical-graph-snapshot.v1"] = "canonical-graph-snapshot.v1"
    case_id: UUID
    commit_id: UUID
    commit_seq: int = Field(ge=0)
    entities: list[dict[str, JsonValue]] = Field(max_length=100_000)
    facts: list[dict[str, JsonValue]] = Field(max_length=1_000_000)
    relations: list[dict[str, JsonValue]] = Field(max_length=1_000_000)
    graph_digest: Sha256


class EvidenceSubgraphResult(ContractModel):
    contract_version: Literal["evidence-subgraph-result.v1"] = "evidence-subgraph-result.v1"
    case_id: UUID
    commit_id: UUID
    commit_seq: int = Field(ge=0)
    entities: list[dict[str, JsonValue]] = Field(max_length=100_000)
    facts: list[dict[str, JsonValue]] = Field(max_length=1_000_000)
    relations: list[dict[str, JsonValue]] = Field(max_length=1_000_000)
    graph_digest: Sha256
    source: Literal["neo4j_projection", "postgres_canonical"]
