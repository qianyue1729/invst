# pyright: reportArgumentType=false
# pyright: reportAttributeAccessIssue=false
"""SK-E12/E13/E15: phase refresh, waiting yield and stale-state stop."""

from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

import pytest
from langchain.agents.middleware import ModelRequest, ModelResponse
from langchain_core.language_models.fake_chat_models import FakeMessagesListChatModel
from langchain_core.messages import AIMessage, HumanMessage
from langgraph.runtime import Runtime

from invst.app.alert_tracing_agent.middleware import (
    ModelInvocationForbidden,
    PhaseContractMiddleware,
    StateConstraintMiddleware,
)
from invst.app.alert_tracing_agent.runtime import (
    ActivationRuntimeContext,
    CanonicalAgentState,
    HostFinalizationRequested,
)
from invst.app.alert_tracing_agent.tools import (
    GatewayToolExecutor,
    StaleAgentState,
    bind_tool_context,
    create_gateway_tools,
)
from invst.contracts.enums import SopPhase
from invst.contracts.skills import RuntimeTaskEnvelope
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


class TestEnvelopeBuilder:
    def build(
        self, state: CanonicalAgentState, context: ActivationRuntimeContext
    ) -> RuntimeTaskEnvelope:
        prompt_phase = context.finalization_phase or state.phase
        return RuntimeTaskEnvelope.model_validate(
            {
                "control": {
                    "invocation_id": uuid4(),
                    "task_id": uuid4(),
                    "subagent_thread_id": uuid4(),
                    "activation_id": state.activation_id,
                    "canonical_phase": state.phase,
                    "state_version": state.state_version,
                    "phase_contract": f"{prompt_phase.value.lower()}-test.v1",
                    "autonomy_policy_version": "test-policy.v1",
                    "case_id": state.case_id,
                    "commit_id": state.commit_id,
                    "tree_version": 1,
                    "graph_version": 1,
                    "asset_context": {"mode": "APPROVED"},
                    "access_scope": {
                        "deployment_id": uuid4(),
                        "data_source_instance_ids": [uuid4()],
                        "allowed_time_range": {
                            "start": datetime.now(UTC) - timedelta(hours=1),
                            "end": datetime.now(UTC),
                        },
                    },
                    "budget": {
                        "input_tokens_remaining": 1000,
                        "output_tokens_max": 500,
                        "context_tool_calls_remaining": context.tool_calls_remaining,
                        "raw_records_remaining": 20,
                    },
                    "allowed_actions": [],
                    "activation_budget": {
                        "model_steps_remaining": context.model_steps_remaining,
                        "tool_calls_remaining": context.tool_calls_remaining,
                        "wall_time_ms_remaining": context.wall_time_ms_remaining,
                    },
                    "task": {},
                    "output_schema": "activation-final.v1",
                }
            }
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
        state.case_id,
        state.activation_id,
        provider,
        4,
        8,
        10_000,
        envelope_builder=TestEnvelopeBuilder(),
    )


def request_for(context: ActivationRuntimeContext) -> ModelRequest[ActivationRuntimeContext]:
    return ModelRequest(
        model=FakeMessagesListChatModel(responses=[AIMessage(content="done")]),
        messages=[],
        tools=create_gateway_tools(GatewayToolExecutor.schema_only()),
        runtime=Runtime(context=context),
    )


def test_phase_change_rebuilds_prompt_and_tool_projection() -> None:
    provider, context = setup_context()
    state_middleware = StateConstraintMiddleware()
    phase_middleware = PhaseContractMiddleware(PromptBundle.load())
    captured: list[tuple[set[str], str]] = []
    envelopes: list[RuntimeTaskEnvelope] = []

    def capture(request: ModelRequest[ActivationRuntimeContext]) -> ModelResponse[Any]:
        envelope_message = next(
            message
            for message in request.messages
            if isinstance(message, HumanMessage)
            and str(message.content).startswith("TRUSTED HOST RUNTIME ENVELOPE\n")
        )
        envelopes.append(
            RuntimeTaskEnvelope.model_validate_json(
                str(envelope_message.content).removeprefix(
                    "TRUSTED HOST RUNTIME ENVELOPE\n"
                )
            )
        )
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
    assert [item.control.canonical_phase for item in envelopes] == [
        SopPhase.PLANNING,
        SopPhase.CONCLUDING,
    ]


def test_querying_phase_never_invokes_model() -> None:
    provider, context = setup_context()
    provider.advance(SopPhase.QUERYING)
    with pytest.raises(ModelInvocationForbidden, match="QUERYING"):
        StateConstraintMiddleware().wrap_model_call(
            request_for(context), lambda _: ModelResponse(result=[])
        )


def test_gateway_yield_short_circuits_before_another_model_call() -> None:
    provider, context = setup_context()
    state_middleware = StateConstraintMiddleware()
    context.stop_requested = True
    context.stop_disposition = "YIELD"
    context.stop_reason = "WAITING_EXTERNAL"
    context.finalization_phase = SopPhase.PLANNING
    provider.advance(SopPhase.QUERYING)

    def capture(request: ModelRequest[ActivationRuntimeContext]) -> ModelResponse[Any]:
        del request
        raise AssertionError("model should not be called after a Gateway stop directive")

    with pytest.raises(HostFinalizationRequested, match="YIELD"):
        state_middleware.wrap_model_call(
            request_for(context),
            capture,
        )

    assert context.expected_state_version == provider.state.state_version
    assert context.current_state == provider.state


def test_phase_contract_can_still_render_host_finalization_prompt_if_called_directly() -> None:
    _provider, context = setup_context()
    phase_middleware = PhaseContractMiddleware(PromptBundle.load())
    context.stop_requested = True
    context.stop_disposition = "YIELD"
    context.stop_reason = "WAITING_EXTERNAL"
    context.finalization_phase = SopPhase.PLANNING
    context.current_state = context.state_provider.load(context.case_id)
    captured: list[tuple[list[Any], str]] = []

    def capture(request: ModelRequest[ActivationRuntimeContext]) -> ModelResponse[Any]:
        captured.append(
            (
                list(request.tools),
                str(request.system_message.content if request.system_message else ""),
            )
        )
        return ModelResponse(result=[AIMessage(content="done")])

    phase_middleware.wrap_model_call(request_for(context), capture)

    assert "HOST ACTIVATION FINALIZATION" in captured[0][1]
    assert "WAITING_EXTERNAL" in captured[0][1]


def test_tool_call_stops_when_state_changes_after_model_projection() -> None:
    provider, context = setup_context()
    StateConstraintMiddleware().wrap_model_call(
        request_for(context), lambda _: ModelResponse(result=[AIMessage(content="ready")])
    )
    provider.advance(SopPhase.CONCLUDING)
    executor = GatewayToolExecutor.schema_only()
    with bind_tool_context(context), pytest.raises(StaleAgentState):
        executor.execute(GatewayToolName.REQUEST_CONCLUSION.value, {})
