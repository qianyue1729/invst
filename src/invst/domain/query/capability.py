"""Provider-neutral inputs to deterministic Intent compilation.

The model-facing :class:`InvestigationIntent` deliberately contains no provider
parameters. The types in this module are host-supplied, immutable metadata used
by the compiler to choose a read-only capability, data source, and physical
fields.
"""

from typing import Literal
from uuid import UUID

from pydantic import Field, JsonValue, model_validator

from invst.contracts.autonomy import ProviderAlertDescriptor, ProviderBaselineVersion
from invst.contracts.base import ContractModel, NonEmptyStr, OpaqueRef, TimeRange
from invst.contracts.compiler import CompilerAssetRef
from invst.contracts.skills.planning import EntityType, InvestigationIntent, TargetEntity


class EvidenceFieldMapping(ContractModel):
    """Map a semantic evidence type to fields declared by a capability schema."""

    evidence_type: NonEmptyStr
    provider_fields: list[NonEmptyStr] = Field(min_length=1, max_length=100)


class CapabilityArgumentBindings(ContractModel):
    """Names of structured input properties; never a query template or DSL."""

    data_source: NonEmptyStr
    entities: NonEmptyStr
    start: NonEmptyStr
    end: NonEmptyStr
    fields: NonEmptyStr
    max_results: NonEmptyStr

    @model_validator(mode="after")
    def require_distinct_properties(self) -> "CapabilityArgumentBindings":
        values = (
            self.data_source,
            self.entities,
            self.start,
            self.end,
            self.fields,
            self.max_results,
        )
        if len(set(values)) != len(values):
            raise ValueError("capability argument bindings must be distinct")
        return self


class QueryCapabilityMetadata(ContractModel):
    """Pinned metadata for one structured, provider-owned read capability."""

    capability_snapshot_ref: UUID
    capability_ref: OpaqueRef
    data_source_ref: UUID
    supported_activities: list[NonEmptyStr] = Field(min_length=1, max_length=100)
    supported_entity_types: list[EntityType] = Field(min_length=1, max_length=20)
    evidence_field_mappings: list[EvidenceFieldMapping] = Field(min_length=1, max_length=100)
    argument_bindings: CapabilityArgumentBindings
    fixed_arguments: dict[str, JsonValue] = Field(default_factory=dict, max_length=100)
    input_schema: dict[str, JsonValue]
    output_schema: dict[str, JsonValue]
    result_schema_ref: OpaqueRef
    record_paths: list[NonEmptyStr] = Field(min_length=1, max_length=100)
    read_only: bool
    read_only_declaration_ref: OpaqueRef | None = None
    available_time_range: TimeRange | None = None
    max_window_seconds: int = Field(gt=0)
    max_entities: int = Field(gt=0, le=1000)
    max_results: int = Field(gt=0)
    max_rows_per_call: int = Field(gt=0)
    estimated_rows_per_entity_hour: int = Field(gt=0)
    bytes_per_row: int = Field(gt=0)
    cost_units_per_call: int = Field(gt=0)

    @model_validator(mode="after")
    def validate_declarative_metadata(self) -> "QueryCapabilityMetadata":
        evidence_types = [item.evidence_type for item in self.evidence_field_mappings]
        if len(set(evidence_types)) != len(evidence_types):
            raise ValueError("evidence field mappings must have unique evidence types")
        bound_names = {
            self.argument_bindings.data_source,
            self.argument_bindings.entities,
            self.argument_bindings.start,
            self.argument_bindings.end,
            self.argument_bindings.fields,
            self.argument_bindings.max_results,
        }
        overlap = bound_names.intersection(self.fixed_arguments)
        if overlap:
            raise ValueError(
                "fixed arguments cannot replace compiler-owned bindings: "
                + ", ".join(sorted(overlap))
            )
        return self


# A short public name is convenient for callers and keeps the model independent
# of any concrete Provider implementation.
CapabilityMetadata = QueryCapabilityMetadata


class QueryBudgetSnapshot(ContractModel):
    """Remaining compilation-time budget; reservation remains a later transaction."""

    budget_view_ref: OpaqueRef
    calls_remaining: int = Field(ge=0)
    rows_remaining: int = Field(ge=0)
    bytes_remaining: int = Field(ge=0)
    cost_units_remaining: int = Field(ge=0)


class QueryConnectionConstraints(ContractModel):
    """Host-injected authorization constraints for the current Case."""

    connection_constraint_ref: OpaqueRef
    read_only: bool
    authorized_data_source_refs: list[UUID] = Field(default_factory=list, max_length=100)
    authorized_capability_refs: list[OpaqueRef] = Field(default_factory=list, max_length=100)
    authorized_fields: list[NonEmptyStr] = Field(default_factory=list, max_length=1000)
    additional_entity_anchors: list[TargetEntity] = Field(default_factory=list, max_length=1000)
    allowed_time_range: TimeRange | None = None


class ParentIntentCompilation(ContractModel):
    """Immutable parent state needed to prove a refinement is strictly narrower."""

    intent_ref: UUID
    intent: InvestigationIntent
    max_results: int = Field(ge=0)
    feedback_ref: UUID | None = None


class QueryCompilationRequest(ContractModel):
    """Complete deterministic compiler input assembled outside the model boundary."""

    contract_version: Literal["query-compilation-request.v1"] = "query-compilation-request.v1"
    intent_ref: UUID
    intent: InvestigationIntent
    provider_baseline: ProviderBaselineVersion
    alert_descriptor: ProviderAlertDescriptor
    asset_ref: CompilerAssetRef
    capability_snapshot_ref: UUID
    capabilities: list[QueryCapabilityMetadata] = Field(min_length=1, max_length=100)
    connection_constraints: QueryConnectionConstraints
    budget: QueryBudgetSnapshot
    parent: ParentIntentCompilation | None = None
    attempt_index: int = Field(default=1, ge=1)


__all__ = [
    "CapabilityArgumentBindings",
    "CapabilityMetadata",
    "EvidenceFieldMapping",
    "ParentIntentCompilation",
    "QueryBudgetSnapshot",
    "QueryCapabilityMetadata",
    "QueryCompilationRequest",
    "QueryConnectionConstraints",
]
