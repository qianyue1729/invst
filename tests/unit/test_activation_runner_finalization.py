from uuid import uuid4

import pytest

from invst.app.alert_tracing_agent.runner import DeepAgentActivationRunner
from invst.app.alert_tracing_agent.runtime import (
    ActivationRuntimeContext,
    CanonicalAgentState,
    EphemeralRawCache,
    HostFinalizationRequested,
)
from invst.contracts.enums import SopPhase


class _StateProvider:
    def __init__(self, state: CanonicalAgentState) -> None:
        self._state = state

    def load(self, case_id):
        assert case_id == self._state.case_id
        return self._state


class _MissingStructuredHarness:
    def __init__(self, *, stop_requested: bool) -> None:
        self._stop_requested = stop_requested

    def invoke(self, inputs, context):
        del inputs
        if self._stop_requested:
            context.stop_requested = True
            context.stop_disposition = "YIELD"
            context.stop_reason = "WAITING_EXTERNAL"
        return {"messages": []}


class _HostStopHarness:
    def invoke(self, inputs, context):
        del inputs
        context.stop_requested = True
        context.stop_disposition = "YIELD"
        context.stop_reason = "WAITING_EXTERNAL"
        raise HostFinalizationRequested("gateway requested YIELD")


def _context() -> ActivationRuntimeContext:
    case_id = uuid4()
    state = CanonicalAgentState(
        case_id=case_id,
        activation_id=uuid4(),
        phase=SopPhase.PLANNING,
        state_version=7,
        commit_id=uuid4(),
        allowed_tool_names=frozenset(),
    )
    return ActivationRuntimeContext(
        case_id=case_id,
        activation_id=state.activation_id,
        state_provider=_StateProvider(state),
        model_steps_remaining=1,
        tool_calls_remaining=1,
        wall_time_ms_remaining=1000,
        current_state=state,
    )


def test_runner_synthesizes_final_when_gateway_already_requested_stop() -> None:
    runner = DeepAgentActivationRunner(
        _MissingStructuredHarness(stop_requested=True), EphemeralRawCache()
    )

    final = runner.run(task="finish activation", context=_context())

    assert final.disposition.value == "YIELDED"
    assert final.reason_code == "WAITING_EXTERNAL"
    assert final.working_summary.objective == "continue canonical alert investigation"


def test_runner_synthesizes_final_when_middleware_short_circuits_stop() -> None:
    runner = DeepAgentActivationRunner(_HostStopHarness(), EphemeralRawCache())

    final = runner.run(task="finish activation", context=_context())

    assert final.disposition.value == "YIELDED"
    assert final.reason_code == "WAITING_EXTERNAL"


def test_runner_still_fails_closed_without_gateway_stop() -> None:
    runner = DeepAgentActivationRunner(
        _MissingStructuredHarness(stop_requested=False), EphemeralRawCache()
    )

    with pytest.raises(RuntimeError, match="Deep Agent ended without ActivationFinal"):
        runner.run(task="finish activation", context=_context())
