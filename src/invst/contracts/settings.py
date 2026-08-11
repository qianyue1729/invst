"""Finite, versioned deployment settings."""

from enum import StrEnum
from typing import Literal, Self

from pydantic import Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from invst.contracts.base import ContractModel, NonEmptyStr


class Environment(StrEnum):
    DEVELOPMENT = "development"
    TEST = "test"
    PRODUCTION = "production"


class CaseLimits(ContractModel):
    max_rounds: int = Field(default=8, gt=0)
    max_query_actions: int = Field(default=40, gt=0)


class RoundLimits(ContractModel):
    max_actions: int = Field(default=5, gt=0)


class IntentLimits(ContractModel):
    max_refinements: int = Field(default=3, gt=0)


class ConclusionLimits(ContractModel):
    max_repairs: int = Field(default=2, ge=0)


class QueryLimits(ContractModel):
    max_attempts: int = Field(default=3, gt=0)
    timeout_seconds: int = Field(default=30, gt=0)


class WorkerLimits(ContractModel):
    lease_seconds: int = Field(default=60, gt=0)


class ContextLimits(ContractModel):
    graph_max_hops: int = Field(default=3, gt=0)
    raw_max_records_per_call: int = Field(default=20, gt=0)
    raw_max_bytes_per_call: int = Field(default=262_144, gt=0)


class ProjectionLimits(ContractModel):
    neo4j_probe_ms: int = Field(default=1000, gt=0)


class ModelLimits(ContractModel):
    schema_repair_attempts: int = Field(default=1, ge=0)


class ActivationLimits(ContractModel):
    max_model_steps: int = Field(default=12, gt=0)
    max_tool_calls: int = Field(default=16, gt=0)
    timeout_seconds: int = Field(default=120, gt=0)
    lease_seconds: int = Field(default=180, gt=0)


class WakeupLimits(ContractModel):
    max_attempts: int = Field(default=5, gt=0)


class ProductionBounds(ContractModel):
    token_limit: int | None = Field(default=None, gt=0)
    row_limit: int | None = Field(default=None, gt=0)
    byte_limit: int | None = Field(default=None, gt=0)
    cost_unit_limit: int | None = Field(default=None, gt=0)
    wall_time_ms_limit: int | None = Field(default=None, gt=0)
    raw_retention_days: int | None = Field(default=None, gt=0)


class ProviderConfig(ContractModel):
    model_id: NonEmptyStr | None = None
    object_provider: NonEmptyStr | None = None
    kms_provider: NonEmptyStr | None = None
    alert_escalation_adapter: NonEmptyStr | None = None


class Settings(BaseSettings):
    """Settings.v1; production cannot inherit open-ended development placeholders."""

    model_config = SettingsConfigDict(
        env_prefix="INVST_",
        env_nested_delimiter="__",
        extra="forbid",
        frozen=True,
    )

    contract_version: Literal["settings.v1"] = "settings.v1"
    environment: Environment = Environment.DEVELOPMENT
    case: CaseLimits = Field(default_factory=CaseLimits)
    round: RoundLimits = Field(default_factory=RoundLimits)
    intent: IntentLimits = Field(default_factory=IntentLimits)
    conclusion: ConclusionLimits = Field(default_factory=ConclusionLimits)
    query: QueryLimits = Field(default_factory=QueryLimits)
    worker: WorkerLimits = Field(default_factory=WorkerLimits)
    context: ContextLimits = Field(default_factory=ContextLimits)
    projection: ProjectionLimits = Field(default_factory=ProjectionLimits)
    model: ModelLimits = Field(default_factory=ModelLimits)
    activation: ActivationLimits = Field(default_factory=ActivationLimits)
    wakeup: WakeupLimits = Field(default_factory=WakeupLimits)
    production_bounds: ProductionBounds = Field(default_factory=ProductionBounds)
    providers: ProviderConfig = Field(default_factory=ProviderConfig)

    @model_validator(mode="after")
    def production_requires_explicit_finite_bounds_and_providers(self) -> Self:
        if self.environment is not Environment.PRODUCTION:
            return self
        missing_bounds = [
            name for name, value in self.production_bounds.model_dump().items() if value is None
        ]
        missing_providers = [
            name for name, value in self.providers.model_dump().items() if value is None
        ]
        if missing_bounds or missing_providers:
            missing = ", ".join([*missing_bounds, *missing_providers])
            raise ValueError(f"production settings require explicit values for: {missing}")
        return self
