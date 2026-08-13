"""Ports required by the provider-backed autonomous investigation loop.

The Agent runtime owns orchestration only. Catalog resolution, Intent
compilation, Provider query execution, and canonical persistence remain behind
replaceable application ports.
"""

import importlib
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Protocol

from invst.application.ports import CanonicalRepository
from invst.contracts.autonomy import (
    IntentCompilationResult,
    ProviderAlertDescriptor,
    ProviderBaselineVersion,
)
from invst.contracts.compiler import IntentCompilerRequest, IntentCompilerResponse
from invst.workers.query import QueryExecutionResult


class ProviderCatalogPort(Protocol):
    """Resolve one immutable baseline/alert pair selected outside the model."""

    def resolve(
        self, alert_ref: str | None = None
    ) -> tuple[ProviderBaselineVersion, ProviderAlertDescriptor]: ...


class IntentCompilerPort(Protocol):
    """Compile a model-authored semantic Intent at the ORC-01 boundary."""

    def compile(
        self, request: IntentCompilerRequest
    ) -> IntentCompilerResponse | IntentCompilationResult: ...


class ReadonlyProviderPort(Protocol):
    """Execute only a compiler-produced, frozen read-only plan."""

    def execute(self, query_plan: Mapping[str, Any]) -> QueryExecutionResult: ...


@dataclass(frozen=True, slots=True)
class ProviderRuntimePorts:
    """Provider-backed dependencies supplied by deployment wiring."""

    catalog: ProviderCatalogPort
    compiler: IntentCompilerPort
    query: ReadonlyProviderPort


def load_provider_runtime_ports(factory_ref: str) -> ProviderRuntimePorts:
    """Load deployment wiring without providing an in-process fallback implementation."""

    if not factory_ref or ":" not in factory_ref:
        raise RuntimeError(
            "provider evaluation requires INVST_PROVIDER_PORT_FACTORY=module:callable; "
            "offline fallback is forbidden"
        )
    module_name, factory_name = factory_ref.rsplit(":", maxsplit=1)
    factory = getattr(importlib.import_module(module_name), factory_name)
    ports = factory()
    for name in ("catalog", "compiler", "query"):
        if not hasattr(ports, name):
            raise RuntimeError(f"Provider port factory result is missing {name}")
    return ports


class AutonomousRepositoryPort(CanonicalRepository, Protocol):
    """Marker Protocol: persistence is called only through the canonical port."""


__all__ = [
    "AutonomousRepositoryPort",
    "IntentCompilerPort",
    "ProviderCatalogPort",
    "ProviderRuntimePorts",
    "ReadonlyProviderPort",
    "load_provider_runtime_ports",
]
