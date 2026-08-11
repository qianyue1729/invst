"""ORC-01 intent-to-query compiler contracts."""

from typing import Annotated, Literal
from uuid import UUID

from pydantic import Field, JsonValue, RootModel

from invst.contracts.base import ContractModel, NonEmptyStr, OpaqueRef, Sha256
from invst.contracts.enums import AssetMode
from invst.contracts.skills.planning import InvestigationIntent


class ParentIntentFeedback(ContractModel):
    intent_ref: UUID | None = None
    feedback_ref: UUID | None = None


class CompilerAssetRef(ContractModel):
    mode: AssetMode
    version_or_digest: NonEmptyStr


class IntentCompilerRequest(ContractModel):
    contract_version: Literal["intent-compiler-request.v1"] = "intent-compiler-request.v1"
    case_id: UUID
    round_id: UUID
    intent_ref: UUID
    intent: InvestigationIntent
    parent_intent_and_feedback: ParentIntentFeedback
    asset_ref: CompilerAssetRef
    capability_snapshot_ref: UUID
    connection_constraint_ref: OpaqueRef
    budget_view_ref: OpaqueRef


class ReadOnlyProof(ContractModel):
    declaration_ref: OpaqueRef
    verdict: Literal["VERIFIED"] = "VERIFIED"


class CollectionScope(ContractModel):
    entities: list[NonEmptyStr] = Field(max_length=1000)
    start: str
    end: str
    fields: list[NonEmptyStr] = Field(max_length=1000)
    max_results: int = Field(ge=0)


class ExpectedResultContract(ContractModel):
    record_paths: list[NonEmptyStr] = Field(min_length=1, max_length=100)
    schema_ref: OpaqueRef


class EstimatedUsage(ContractModel):
    calls: int = Field(ge=0)
    rows: int = Field(ge=0)
    bytes: int = Field(ge=0)
    cost_units: int = Field(ge=0)


class QueryPlan(ContractModel):
    plan_id: UUID
    intent_ref: UUID
    asset_ref: CompilerAssetRef
    capability_ref: OpaqueRef
    schema_fingerprint: Sha256
    read_only_proof: ReadOnlyProof
    arguments: dict[str, JsonValue]
    collection_scope: CollectionScope
    expected_result_contract: ExpectedResultContract
    estimated_usage: EstimatedUsage
    plan_digest: Sha256


class CompiledQueryPlan(ContractModel):
    contract_version: Literal["compiled-query-plan.v1"] = "compiled-query-plan.v1"
    kind: Literal["COMPILED"] = "COMPILED"
    query_plan: QueryPlan


class RefinementViolation(ContractModel):
    dimension: Literal["TIME", "ENTITIES", "FIELDS", "RESULT_SCALE", "CAPABILITY"]
    requested: dict[str, JsonValue]
    allowed: dict[str, JsonValue]


class IntentRefinement(ContractModel):
    feedback_id: UUID
    intent_ref: UUID
    code: Literal[
        "BUDGET_CALLS",
        "BUDGET_ROWS",
        "BUDGET_COST",
        "TIME_WINDOW",
        "PERMISSION",
        "RETENTION",
        "CAPABILITY_UNMAPPED",
        "SCHEMA_DRIFT",
        "UNCOMPILABLE",
        "NON_MONOTONIC_REFINEMENT",
    ]
    violations: list[RefinementViolation] = Field(min_length=1, max_length=10)
    required_narrowing: list[Literal["TIME", "ENTITIES", "FIELDS", "RESULT_SCALE"]]
    must_not_widen: list[Literal["TIME", "ENTITIES", "FIELDS", "RESULT_SCALE"]]
    parent_comparison_digest: Sha256
    attempt_index: int = Field(ge=1)


class IntentRefinementFeedback(ContractModel):
    contract_version: Literal["intent-refinement-feedback.v1"] = (
        "intent-refinement-feedback.v1"
    )
    kind: Literal["REFINE"] = "REFINE"
    feedback: IntentRefinement


CompilerResponseValue = Annotated[
    CompiledQueryPlan | IntentRefinementFeedback, Field(discriminator="kind")
]


class IntentCompilerResponse(RootModel[CompilerResponseValue]):
    pass
