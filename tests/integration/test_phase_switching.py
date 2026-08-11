# pyright: reportArgumentType=false
# pyright: reportAttributeAccessIssue=false
"""SK-E12/E13/E15: phase refresh, waiting yield and stale-state stop."""

from typing import Any
from uuid import uuid4

import pytest
from langchain.agents.middleware import ModelRequest, ModelResponse
from langchain_core.language_models.fake_chat_models import FakeMessagesListChatModel
from langchain_core.messages import AIMessage
from langgraph.runtime import Runtime

from invst.app.alert_tracing_agent.middleware import (
    ModelInvocationForbidden,
    PhaseContractMiddleware,
    StateConstraintMiddleware,
)
from invst.app.alert_tracing_agent.runtime import (
    ActivationRuntimeContext,
    CanonicalAgentState,
)
from invst.app.alert_tracing_agent.tools import (
    GatewayToolExecutor,
    StaleAgentState,
    bind_tool_context,
    create_gateway_tools,
)
from invst.contracts.enums import SopPhase
from invst.contracts.tools import GATEWAY_TOOLS_BY_PHASE, GatewayToolName
from invst.prompts import PromptBundle


class MutableProvider:
    def __init__(self, state: CanonicalAgentState) -> None:
        self.state = state

    def load(self, case_id: Any) -> CanonicalAgentState:
        assert case_id == self.state.case_id
        return self.state

    def advance(self, phase: SopPhase) -> None:
        self.state = CanonicalAgentState(
            self.state.case_id,
            self.state.activation_id,
            phase,
            self.state.state_version + 1,
            uuid4(),
            frozenset(name.value for name in GATEWAY_TOOLS_BY_PHASE[phase]),
        )


def setup_context() -> tuple[MutableProvider, ActivationRuntimeContext]:
    state = CanonicalAgentState(
        uuid4(),
        uuid4(),
        SopPhase.PLANNING,
        1,
        uuid4(),
        frozenset(name.value for name in GATEWAY_TOOLS_BY_PHASE[SopPhase.PLANNING]),
    )
    provider = MutableProvider(state)
    return provider, ActivationRuntimeContext(
        state.case_id, state.activation_id, provider, 4, 8, 10_000
    )


def request_for(context: ActivationRuntimeContext) -> ModelRequest[ActivationRuntimeContext]:
    return ModelRequest(
        model=FakeMessagesListChatModel(responses=[AIMessage(content="done")]),
        messages=[],
        tools=create_gateway_tools(GatewayToolExecutor()),
        runtime=Runtime(context=context),
    )


def test_phase_change_rebuilds_prompt_and_tool_projection() -> None:
    provider, context = setup_context()
    state_middleware = StateConstraintMiddleware()
    phase_middleware = PhaseContractMiddleware(PromptBundle.load())
    captured: list[tuple[set[str], str]] = []

    def capture(request: ModelRequest[ActivationRuntimeContext]) -> ModelResponse[Any]:
        captured.append(
            (
                {tool.name for tool in request.tools},
                str(request.system_message.content if request.system_message else ""),
            )
        )
        return ModelResponse(result=[AIMessage(content="done")])

    def with_phase(request: ModelRequest[ActivationRuntimeContext]) -> ModelResponse[Any]:
        return phase_middleware.wrap_model_call(request, capture)

    state_middleware.wrap_model_call(request_for(context), with_phase)
    provider.advance(SopPhase.CONCLUDING)
    state_middleware.wrap_model_call(request_for(context), with_phase)

    assert captured[0][0] == {name.value for name in GATEWAY_TOOLS_BY_PHASE[SopPhase.PLANNING]}
    assert captured[1][0] == {name.value for name in GATEWAY_TOOLS_BY_PHASE[SopPhase.CONCLUDING]}
    assert "plan the next semantic investigation frontier" in captured[0][1]
    assert "synthesize the canonical investigation tree" in captured[1][1]


def test_querying_phase_never_invokes_model() -> None:
    provider, context = setup_context()
    provider.advance(SopPhase.QUERYING)
    with pytest.raises(ModelInvocationForbidden, match="QUERYING"):
        StateConstraintMiddleware().wrap_model_call(
            request_for(context), lambda _: ModelResponse(result=[])
        )


def test_gateway_yield_allows_one_tool_free_activation_final_call() -> None:
    provider, context = setup_context()
    state_middleware = StateConstraintMiddleware()
    phase_middleware = PhaseContractMiddleware(PromptBundle.load())
    context.stop_requested = True
    context.stop_disposition = "YIELD"
    context.stop_reason = "WAITING_EXTERNAL"
    context.finalization_phase = SopPhase.PLANNING
    provider.advance(SopPhase.QUERYING)
    captured: list[tuple[list[Any], str]] = []

    def capture(request: ModelRequest[ActivationRuntimeContext]) -> ModelResponse[Any]:
        captured.append(
            (
                list(request.tools),
                str(request.system_message.content if request.system_message else ""),
            )
        )
        return ModelResponse(result=[AIMessage(content="done")])

    state_middleware.wrap_model_call(
        request_for(context),
        lambda request: phase_middleware.wrap_model_call(request, capture),
    )

    assert captured[0][0] == []
    assert "HOST ACTIVATION FINALIZATION" in captured[0][1]
    assert "WAITING_EXTERNAL" in captured[0][1]


def test_tool_call_stops_when_state_changes_after_model_projection() -> None:
    provider, context = setup_context()
    StateConstraintMiddleware().wrap_model_call(
        request_for(context), lambda _: ModelResponse(result=[AIMessage(content="ready")])
    )
    provider.advance(SopPhase.CONCLUDING)
    executor = GatewayToolExecutor()
    with bind_tool_context(context), pytest.raises(StaleAgentState):
        executor.execute(GatewayToolName.REQUEST_CONCLUSION.value, {})
