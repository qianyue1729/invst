"""Boundary runner for one uncheckpointed bounded Deep Agent activation."""

from typing import Any, Protocol

from langchain_core.messages import HumanMessage

from invst.app.alert_tracing_agent.runtime import (
    ActivationRuntimeContext,
    EphemeralRawCache,
    HostFinalizationRequested,
)
from invst.contracts.skills import ActivationFinal

FINAL_DISPOSITION_BY_GATEWAY_DIRECTIVE = {
    "YIELD": "YIELDED",
    "TERMINAL": "TERMINAL",
    "SUPERSEDED": "SUPERSEDED",
}


class ActivationFinalMissing(RuntimeError):
    """The model stopped without a Gateway stop directive or structured final."""


class ActivationHarness(Protocol):
    """Minimal runner dependency; real and test harnesses share this boundary."""

    def invoke(
        self,
        inputs: dict[str, Any],
        context: ActivationRuntimeContext,
    ) -> dict[str, Any]: ...


class DeepAgentActivationRunner:
    def __init__(self, harness: ActivationHarness, raw_cache: EphemeralRawCache) -> None:
        self._harness = harness
        self._raw_cache = raw_cache

    def run(self, *, task: str, context: ActivationRuntimeContext) -> ActivationFinal:
        try:
            try:
                result: dict[str, Any] = self._harness.invoke(
                    {"messages": [HumanMessage(content=task)]}, context
                )
            except HostFinalizationRequested:
                if context.stop_requested and context.stop_disposition in (
                    FINAL_DISPOSITION_BY_GATEWAY_DIRECTIVE
                ):
                    return _host_confirmed_activation_final(context)
                raise
            structured = result.get("structured_response")
            if structured is None:
                if context.stop_requested and context.stop_disposition in (
                    FINAL_DISPOSITION_BY_GATEWAY_DIRECTIVE
                ):
                    return _host_confirmed_activation_final(context)
                raise ActivationFinalMissing("Deep Agent ended without ActivationFinal.v1")
            return ActivationFinal.model_validate(structured)
        finally:
            self._raw_cache.purge_activation(context.activation_id)


def _host_confirmed_activation_final(context: ActivationRuntimeContext) -> ActivationFinal:
    state = context.current_state or context.state_provider.load(context.case_id)
    return ActivationFinal.model_validate(
        {
            "contract_version": "activation-final.v1",
            "activation_id": str(context.activation_id),
            "observed_state_version": state.state_version,
            "disposition": FINAL_DISPOSITION_BY_GATEWAY_DIRECTIVE[
                str(context.stop_disposition)
            ],
            "reason_code": context.stop_reason or str(context.stop_disposition),
            "working_summary": {
                "objective": "continue canonical alert investigation",
                "selected_frontier_refs": [],
                "pending_semantic_action": None,
                "canonical_refs": [str(state.commit_id)],
            },
        }
    )
