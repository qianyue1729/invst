"""Boundary runner for one uncheckpointed bounded Deep Agent activation."""

from typing import Any

from langchain_core.messages import HumanMessage

from invst.app.alert_tracing_agent.harness import AlertTracingHarness
from invst.app.alert_tracing_agent.runtime import (
    ActivationRuntimeContext,
    EphemeralRawCache,
)
from invst.contracts.skills import ActivationFinal


class DeepAgentActivationRunner:
    def __init__(self, harness: AlertTracingHarness, raw_cache: EphemeralRawCache) -> None:
        self._harness = harness
        self._raw_cache = raw_cache

    def run(self, *, task: str, context: ActivationRuntimeContext) -> ActivationFinal:
        try:
            result: dict[str, Any] = self._harness.invoke(
                {"messages": [HumanMessage(content=task)]}, context
            )
            structured = result.get("structured_response")
            if structured is None:
                raise RuntimeError("Deep Agent ended without ActivationFinal.v1")
            return ActivationFinal.model_validate(structured)
        finally:
            self._raw_cache.purge_activation(context.activation_id)
