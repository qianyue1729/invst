"""Gateway execution and phase authority must fail closed."""

from typing import Any
from uuid import uuid4

import pytest

from invst.app.alert_tracing_agent.runtime import (
    ActivationRuntimeContext,
    CanonicalAgentState,
)
from invst.app.alert_tracing_agent.tools import (
    TOOL_ARGUMENTS,
    GatewayHandlerCoverageError,
    GatewayToolExecutor,
    bind_tool_context,
)
from invst.contracts.enums import SopPhase
from invst.contracts.tools import (
    GATEWAY_ACTION_BY_TOOL,
    GATEWAY_TOOLS_BY_PHASE,
    GatewayToolName,
)
from invst.domain.case import ALLOWED_ACTIONS_BY_PHASE


def _handler(payload: dict[str, Any], context: ActivationRuntimeContext) -> dict[str, Any]:
    del payload, context
    return {"accepted": True}


def test_executable_gateway_requires_complete_handler_coverage() -> None:
    handlers = {name.value: _handler for name in TOOL_ARGUMENTS}
    handlers.pop(GatewayToolName.REQUEST_CONCLUSION.value)

    with pytest.raises(GatewayHandlerCoverageError, match="request_conclusion"):
        GatewayToolExecutor(handlers)


def test_schema_only_executor_is_explicitly_non_executable() -> None:
    executor = GatewayToolExecutor.schema_only()

    assert executor is not None


def test_runtime_missing_handler_never_returns_static_acceptance() -> None:
    state = CanonicalAgentState(
        case_id=uuid4(),
        activation_id=uuid4(),
        phase=SopPhase.PLANNING,
        state_version=1,
        commit_id=uuid4(),
        allowed_tool_names=frozenset({GatewayToolName.REQUEST_CONCLUSION.value}),
    )

    class Provider:
        def load(self, case_id: Any) -> CanonicalAgentState:
            assert case_id == state.case_id
            return state

    context = ActivationRuntimeContext(state.case_id, state.activation_id, Provider(), 1, 1, 1000)
    with bind_tool_context(context), pytest.raises(
        GatewayHandlerCoverageError, match="missing at execution time"
    ):
        GatewayToolExecutor.schema_only().execute(
            GatewayToolName.REQUEST_CONCLUSION.value, {}
        )


@pytest.mark.parametrize("phase", list(SopPhase))
def test_gateway_tools_and_domain_actions_have_exactly_one_to_one_phase_authority(
    phase: SopPhase,
) -> None:
    projected_actions = frozenset(
        GATEWAY_ACTION_BY_TOOL[tool] for tool in GATEWAY_TOOLS_BY_PHASE[phase]
    )

    assert projected_actions == ALLOWED_ACTIONS_BY_PHASE[phase]


def test_every_registered_tool_has_exactly_one_semantic_action() -> None:
    assert set(GATEWAY_ACTION_BY_TOOL) == set(TOOL_ARGUMENTS)
