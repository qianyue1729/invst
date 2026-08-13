"""Dynamic Gateway Tool registry with server-side state revalidation."""

from collections.abc import Callable, Iterable, Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any, Literal

from langchain_core.tools import BaseTool, StructuredTool
from pydantic import Field

from invst.app.alert_tracing_agent.runtime import ActivationRuntimeContext
from invst.contracts.base import ContractModel, NonEmptyStr, OpaqueRef
from invst.contracts.skills import (
    CapabilityAdaptationOutput,
    CaseConclusionOutput,
    EvidenceReviewOutput,
    FrontierPlanningOutput,
)
from invst.contracts.tools import GatewayToolName


class StaleAgentState(RuntimeError):
    pass


class GatewayToolDenied(PermissionError):
    pass


class GatewayHandlerCoverageError(RuntimeError):
    """The Host did not wire every Gateway operation it declared reachable."""

    pass


class CaseSnapshotArgs(ContractModel):
    selectors: list[dict[Literal["kind", "ref"], NonEmptyStr]] = Field(
        default_factory=list, max_length=50
    )
    include: list[Literal["SUMMARY", "NEIGHBORS", "PROVENANCE_SUMMARY"]] = Field(
        default_factory=list, max_length=3
    )
    max_items: int = Field(default=50, ge=1, le=50)


class EvidenceSubgraphArgs(ContractModel):
    seed_entity_refs: list[OpaqueRef] = Field(min_length=1, max_length=20)
    relation_types: list[NonEmptyStr] = Field(default_factory=list, max_length=50)
    max_hops: int = Field(default=3, ge=1, le=3)
    max_nodes: int = Field(default=100, ge=1, le=100)
    max_edges: int = Field(default=200, ge=1, le=200)


class RawFragmentArgs(ContractModel):
    receipt_id: OpaqueRef
    # Empty Receipts must still be read and acknowledged before review.  A zero-selector
    # request is the explicit, auditable EMPTY-result path.
    record_selectors: list[OpaqueRef] = Field(default_factory=list, max_length=20)
    field_paths: list[NonEmptyStr] = Field(default_factory=list, max_length=100)
    purpose: Literal["NORMALIZE_EVENT", "RESOLVE_FIELD_AMBIGUITY"]


class CapabilitySchemaArgs(ContractModel):
    capability_ref: OpaqueRef
    sections: list[Literal["INPUT", "OUTPUT", "ENUMS", "DECLARATIONS"]] = Field(
        min_length=1, max_length=4
    )


class CapabilityCompareArgs(ContractModel):
    capability_ref: OpaqueRef
    approved_schema_fingerprint: NonEmptyStr


class AssetSemanticsArgs(ContractModel):
    asset_ref: OpaqueRef
    sections: list[Literal["FIELD_SEMANTICS", "EVIDENCE_TYPES", "POLICY_SUMMARY"]] = Field(
        min_length=1, max_length=3
    )


CURRENT_TOOL_CONTEXT: ContextVar[ActivationRuntimeContext | None] = ContextVar(
    "invst_gateway_tool_context", default=None
)


@contextmanager
def bind_tool_context(context: ActivationRuntimeContext) -> Iterator[None]:
    token = CURRENT_TOOL_CONTEXT.set(context)
    try:
        yield
    finally:
        CURRENT_TOOL_CONTEXT.reset(token)


class GatewayToolExecutor:
    def __init__(
        self,
        handlers: Mapping[str, Callable[[dict[str, Any], ActivationRuntimeContext], Any]]
        | None = None,
        *,
        required_tools: Iterable[GatewayToolName | str] | None = None,
        validate_handlers: bool = True,
    ) -> None:
        self._handlers = dict(handlers or {})
        required = {
            item.value if isinstance(item, GatewayToolName) else str(item)
            for item in (required_tools if required_tools is not None else TOOL_ARGUMENTS)
        }
        unknown = set(self._handlers) - {item.value for item in TOOL_ARGUMENTS}
        missing = required - self._handlers.keys()
        if validate_handlers and (missing or unknown):
            details: list[str] = []
            if missing:
                details.append(f"missing={sorted(missing)}")
            if unknown:
                details.append(f"unknown={sorted(unknown)}")
            raise GatewayHandlerCoverageError(
                "Gateway handler coverage is incomplete: " + ", ".join(details)
            )

    @classmethod
    def schema_only(cls) -> "GatewayToolExecutor":
        """Build Tool schemas for inspection without creating an executable Host."""

        return cls(validate_handlers=False)

    def execute(self, tool_name: str, payload: dict[str, Any]) -> Any:
        context = CURRENT_TOOL_CONTEXT.get()
        if context is None:
            raise GatewayToolDenied("Gateway Tool has no bound activation context")
        current = context.state_provider.load(context.case_id)
        previous = context.current_state
        if previous is not None and current.state_version != previous.state_version:
            raise StaleAgentState("canonical state version changed before Tool execution")
        if tool_name not in current.allowed_tool_names:
            raise GatewayToolDenied(f"Tool is not allowed in {current.phase.value}")
        if context.tool_calls_remaining <= 0:
            raise GatewayToolDenied("activation Tool budget is exhausted")
        context.tool_calls_remaining -= 1
        context.current_state = current
        handler = self._handlers.get(tool_name)
        if handler is None:
            raise GatewayHandlerCoverageError(
                f"Gateway handler is missing at execution time: {tool_name}"
            )
        result: Any = handler(payload, context)
        if isinstance(result, Mapping):
            directive = str(result.get("activation_directive", ""))
            if directive in {"YIELD", "TERMINAL", "SUPERSEDED"}:
                context.stop_requested = True
                context.stop_disposition = directive
                context.stop_reason = str(result.get("reason_code", directive))
                context.finalization_phase = current.phase
        next_state = context.state_provider.load(context.case_id)
        context.current_state = next_state
        context.expected_state_version = next_state.state_version
        return result


TOOL_ARGUMENTS: dict[GatewayToolName, type[ContractModel]] = {
    GatewayToolName.GET_CASE_SNAPSHOT: CaseSnapshotArgs,
    GatewayToolName.READ_EVIDENCE_SUBGRAPH: EvidenceSubgraphArgs,
    GatewayToolName.READ_RAW_EVIDENCE_FRAGMENT: RawFragmentArgs,
    GatewayToolName.GET_CAPABILITY_SCHEMA: CapabilitySchemaArgs,
    GatewayToolName.COMPARE_CAPABILITY_SCHEMA: CapabilityCompareArgs,
    GatewayToolName.GET_ASSET_SEMANTICS: AssetSemanticsArgs,
    GatewayToolName.SUBMIT_ADAPTATION_CANDIDATE: CapabilityAdaptationOutput,
    GatewayToolName.SUBMIT_INVESTIGATION_INTENTS: FrontierPlanningOutput,
    GatewayToolName.REQUEST_CONCLUSION: FrontierPlanningOutput,
    GatewayToolName.SUBMIT_EVIDENCE_REVIEW: EvidenceReviewOutput,
    GatewayToolName.SUBMIT_CONCLUSION_CANDIDATE: CaseConclusionOutput,
}


def create_gateway_tools(executor: GatewayToolExecutor) -> list[BaseTool]:
    tools: list[BaseTool] = []
    for name, schema in TOOL_ARGUMENTS.items():

        def invoke(_name: str = name.value, **kwargs: Any) -> Any:
            return executor.execute(_name, kwargs)

        tools.append(
            StructuredTool.from_function(
                func=invoke,
                name=name.value,
                description=(
                    "State-constrained Gateway operation. Scope, case, version, authority and "
                    "idempotency are injected by the Host and cannot be supplied by the model."
                ),
                args_schema=schema,
            )
        )
    return tools
