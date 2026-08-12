# pyright: reportArgumentType=false
# pyright: reportAttributeAccessIssue=false
# pyright: reportOptionalMemberAccess=false
"""G-01: the model and Tool executor have an exact, phase-scoped surface."""

from collections.abc import Mapping
from typing import Any
from uuid import uuid4

import pytest
from langchain.agents.middleware import ModelRequest, ModelResponse, ToolCallRequest
from langchain_core.language_models.fake_chat_models import FakeMessagesListChatModel
from langchain_core.messages import AIMessage
from langgraph.runtime import Runtime

from invst.app.alert_tracing_agent.harness import AlertTracingHarness
from invst.app.alert_tracing_agent.middleware import (
    GatewayOnlyToolFirewallMiddleware,
    StateConstraintMiddleware,
)
from invst.app.alert_tracing_agent.runtime import (
    ActivationRuntimeContext,
    CanonicalAgentState,
    EphemeralRawCache,
    ModelAuditSink,
)
from invst.app.alert_tracing_agent.tools import GatewayToolExecutor, create_gateway_tools
from invst.contracts.enums import SopPhase
from invst.contracts.tools import GATEWAY_TOOLS_BY_PHASE, GatewayToolName
from invst.prompts import PromptBundle


class StaticProvider:
    def __init__(self, state: CanonicalAgentState) -> None:
        self.state = state

    def load(self, case_id: Any) -> CanonicalAgentState:
        assert case_id == self.state.case_id
        return self.state


def context_for(phase: SopPhase) -> ActivationRuntimeContext:
    case_id, activation_id, commit_id = uuid4(), uuid4(), uuid4()
    tools = frozenset(name.value for name in GATEWAY_TOOLS_BY_PHASE[phase])
    provider = StaticProvider(
        CanonicalAgentState(case_id, activation_id, phase, 1, commit_id, tools)
    )
    return ActivationRuntimeContext(case_id, activation_id, provider, 4, 8, 10_000)


def property_names(value: Any) -> set[str]:
    if isinstance(value, Mapping):
        names = set(value.get("properties", {}))
        for item in value.values():
            names.update(property_names(item))
        return names
    if isinstance(value, list):
        names: set[str] = set()
        for item in value:
            names.update(property_names(item))
        return names
    return set()


@pytest.mark.parametrize(
    "phase",
    [SopPhase.ADAPTING, SopPhase.PLANNING, SopPhase.REVIEWING, SopPhase.CONCLUDING],
)
def test_model_tool_projection_exactly_matches_canonical_phase(phase: SopPhase) -> None:
    context = context_for(phase)
    tools = create_gateway_tools(GatewayToolExecutor.schema_only())
    request = ModelRequest(
        model=FakeMessagesListChatModel(responses=[AIMessage(content="done")]),
        messages=[],
        tools=tools,
        runtime=Runtime(context=context),
    )
    captured: set[str] = set()

    def handler(projected: ModelRequest[ActivationRuntimeContext]) -> ModelResponse[Any]:
        captured.update(tool.name for tool in projected.tools)
        return ModelResponse(result=[AIMessage(content="done")])

    StateConstraintMiddleware().wrap_model_call(request, handler)
    assert captured == {name.value for name in GATEWAY_TOOLS_BY_PHASE[phase]}


def test_model_tool_arguments_cannot_choose_host_scope_or_idempotency() -> None:
    forbidden = {
        "case_id",
        "activation_id",
        "expected_state_version",
        "commit_id",
        "deployment_id",
        "effect_key",
        "tool_call_id",
    }
    for tool in create_gateway_tools(GatewayToolExecutor.schema_only()):
        assert property_names(tool.args_schema.model_json_schema()).isdisjoint(forbidden)


def test_forged_ambient_tool_call_is_denied_before_execution() -> None:
    request = ToolCallRequest(
        tool_call={"name": "execute", "args": {"command": "whoami"}, "id": "x"},
        tool=None,
        state={},
        runtime=Runtime(),
    )
    with pytest.raises(PermissionError, match="non-Gateway"):
        GatewayOnlyToolFirewallMiddleware().wrap_tool_call(request, lambda _: None)  # type: ignore[arg-type]


def test_real_deep_agents_harness_has_no_checkpointer_or_store() -> None:
    harness = AlertTracingHarness(
        model=FakeMessagesListChatModel(responses=[AIMessage(content="done")]),
        provider_key="fakemessageslistchatmodel",
        executor=GatewayToolExecutor.schema_only(),
        prompts=PromptBundle.load(),
        raw_cache=EphemeralRawCache(),
        audit_sink=ModelAuditSink(),
    )
    assert harness.graph.checkpointer is None
    assert harness.graph.store is None
    assert {tool.name for tool in harness.tools} == {name.value for name in GatewayToolName}
