# pyright: reportMissingTypeArgument=false
"""State, phase, raw-bridge, budget and audit middleware."""

import json
import time
from collections.abc import Callable
from typing import Any

from langchain.agents.middleware import (
    AgentMiddleware,
    ModelRequest,
    ModelResponse,
    ToolCallRequest,
)
from langchain_core.messages import HumanMessage, SystemMessage, ToolMessage
from langchain_core.tools import BaseTool
from langgraph.types import Command

from invst.app.alert_tracing_agent.runtime import (
    ActivationRuntimeContext,
    EphemeralRawCache,
    HostFinalizationRequested,
    ModelAuditSink,
    ModelInvocationAudit,
)
from invst.application.ids import canonical_digest, new_uuid7
from invst.contracts.enums import SopPhase
from invst.contracts.tools import GatewayToolName
from invst.prompts import PromptBundle


class ModelInvocationForbidden(RuntimeError):
    pass


class ActivationBudgetExhausted(RuntimeError):
    pass


def _message_token_usage(messages: list[Any]) -> tuple[int, int]:
    """Read provider-neutral LangChain usage metadata without estimating tokens."""

    input_tokens = 0
    output_tokens = 0
    for message in messages:
        usage = getattr(message, "usage_metadata", None) or {}
        response_metadata = getattr(message, "response_metadata", None) or {}
        legacy = response_metadata.get("token_usage", {})
        input_tokens += int(usage.get("input_tokens", legacy.get("prompt_tokens", 0)) or 0)
        output_tokens += int(usage.get("output_tokens", legacy.get("completion_tokens", 0)) or 0)
    return input_tokens, output_tokens


class GatewayOnlyToolFirewallMiddleware(AgentMiddleware[Any, ActivationRuntimeContext, Any]):
    def wrap_tool_call(
        self,
        request: ToolCallRequest,
        handler: Callable[[ToolCallRequest], ToolMessage | Command[Any]],
    ) -> ToolMessage | Command[Any]:
        allowed = {name.value for name in GatewayToolName}
        tool_name = request.tool.name if request.tool is not None else request.tool_call["name"]
        if tool_name not in allowed:
            raise PermissionError(f"non-Gateway Tool execution denied: {tool_name}")
        return handler(request)


def _runtime_context(request: ModelRequest[ActivationRuntimeContext]) -> ActivationRuntimeContext:
    if request.runtime is None or request.runtime.context is None:
        raise RuntimeError("AlertTracing model call has no activation runtime context")
    return request.runtime.context


class StateConstraintMiddleware(AgentMiddleware[Any, ActivationRuntimeContext, Any]):
    def wrap_model_call(
        self,
        request: ModelRequest[ActivationRuntimeContext],
        handler: Callable[[ModelRequest[ActivationRuntimeContext]], ModelResponse[Any]],
    ) -> ModelResponse[Any]:
        context = _runtime_context(request)
        current = context.state_provider.load(context.case_id)
        if current.activation_id != context.activation_id:
            raise ModelInvocationForbidden("activation no longer owns canonical state")
        if context.stop_requested:
            context.current_state = current
            context.expected_state_version = current.state_version
            raise HostFinalizationRequested(
                f"Gateway requested {context.stop_disposition}: {context.stop_reason}"
            )
        if current.phase in {SopPhase.QUERYING, SopPhase.VERIFYING, SopPhase.TERMINAL}:
            raise ModelInvocationForbidden(f"model cannot run in {current.phase.value}")
        available: dict[str, BaseTool | dict[str, Any]] = {}
        for tool in request.tools:
            if isinstance(tool, BaseTool):
                available[tool.name] = tool
            elif "name" in tool:
                available[str(tool["name"])] = tool
            else:
                available[str(tool["function"]["name"])] = tool
        missing = current.allowed_tool_names - available.keys()
        if missing:
            raise ModelInvocationForbidden(
                f"canonical Gateway Tools are missing: {sorted(missing)}"
            )
        context.current_state = current
        context.expected_state_version = current.state_version
        projected = [available[name] for name in sorted(current.allowed_tool_names)]
        return handler(request.override(tools=projected))


class PhaseContractMiddleware(AgentMiddleware[Any, ActivationRuntimeContext, Any]):
    def __init__(self, prompts: PromptBundle) -> None:
        self._prompts = prompts

    def wrap_model_call(
        self,
        request: ModelRequest[ActivationRuntimeContext],
        handler: Callable[[ModelRequest[ActivationRuntimeContext]], ModelResponse[Any]],
    ) -> ModelResponse[Any]:
        context = _runtime_context(request)
        state = context.current_state or context.state_provider.load(context.case_id)
        if context.envelope_builder is None:
            raise RuntimeError("activation has no typed RuntimeTaskEnvelope builder")
        envelope_model = context.envelope_builder.build(state, context)
        envelope = envelope_model.model_dump_json(exclude_none=True)
        envelope_message = HumanMessage(
            content="TRUSTED HOST RUNTIME ENVELOPE\n" + envelope
        )
        prompt_phase = context.finalization_phase or state.phase
        prompt = self._prompts.system_prompt(prompt_phase, envelope)
        if context.stop_requested:
            prompt += (
                "\n\nHOST ACTIVATION FINALIZATION\n"
                f"The Gateway returned {context.stop_disposition}: {context.stop_reason}. "
                "No more tools are visible. Return ActivationFinal.v1 now. Do not add facts, "
                "retry work, or reinterpret the canonical result."
            )
        return handler(
            request.override(
                system_message=SystemMessage(content=prompt),
                messages=[*request.messages, envelope_message],
            )
        )


class EphemeralRawBridgeMiddleware(AgentMiddleware[Any, ActivationRuntimeContext, Any]):
    def __init__(self, cache: EphemeralRawCache) -> None:
        self._cache = cache

    def wrap_model_call(
        self,
        request: ModelRequest[ActivationRuntimeContext],
        handler: Callable[[ModelRequest[ActivationRuntimeContext]], ModelResponse[Any]],
    ) -> ModelResponse[Any]:
        context = _runtime_context(request)
        handle = context.pending_raw_handle
        if handle is None:
            return handler(request)
        fragment = self._cache.consume(handle, context.activation_id)
        context.pending_raw_handle = None
        block = {
            "block_id": fragment.handle,
            "trust": "UNTRUSTED_EXTERNAL_DATA",
            "source_ref": str(fragment.receipt_id),
            "sha256": fragment.content_sha256,
            "content_json_string": fragment.content_json_string,
        }
        raw_message = HumanMessage(
            content="UNTRUSTED DATA BLOCK\n" + json.dumps(block, sort_keys=True)
        )
        return handler(request.override(messages=[*request.messages, raw_message]))


class ActivationBudgetMiddleware(AgentMiddleware[Any, ActivationRuntimeContext, Any]):
    def wrap_model_call(
        self,
        request: ModelRequest[ActivationRuntimeContext],
        handler: Callable[[ModelRequest[ActivationRuntimeContext]], ModelResponse[Any]],
    ) -> ModelResponse[Any]:
        context = _runtime_context(request)
        if context.model_steps_remaining <= 0 or context.wall_time_ms_remaining <= 0:
            raise ActivationBudgetExhausted("activation model budget is exhausted")
        context.model_steps_remaining -= 1
        started = time.perf_counter_ns()
        response = handler(request)
        elapsed_ms = max(1, (time.perf_counter_ns() - started) // 1_000_000)
        context.wall_time_ms_remaining = max(0, context.wall_time_ms_remaining - elapsed_ms)
        return response


class AuditMiddleware(AgentMiddleware[Any, ActivationRuntimeContext, Any]):
    def __init__(self, sink: ModelAuditSink, prompts: PromptBundle) -> None:
        self._sink = sink
        self._prompts = prompts

    def wrap_model_call(
        self,
        request: ModelRequest[ActivationRuntimeContext],
        handler: Callable[[ModelRequest[ActivationRuntimeContext]], ModelResponse[Any]],
    ) -> ModelResponse[Any]:
        context = _runtime_context(request)
        state = context.current_state or context.state_provider.load(context.case_id)
        invocation_id = new_uuid7()
        context.current_model_invocation_id = invocation_id
        started = time.perf_counter_ns()
        response = handler(request)
        latency_ms = max(1, (time.perf_counter_ns() - started) // 1_000_000)
        system_content = request.system_message.content if request.system_message else ""
        input_shape = [(message.type, len(str(message.content))) for message in request.messages]
        output_shape = [(message.type, len(str(message.content))) for message in response.result]
        input_tokens, output_tokens = _message_token_usage(response.result)
        context.input_tokens_used += input_tokens
        context.output_tokens_used += output_tokens
        self._sink.append(
            ModelInvocationAudit(
                invocation_id=invocation_id,
                case_id=state.case_id,
                activation_id=state.activation_id,
                phase=state.phase,
                state_version=state.state_version,
                model_provider=type(request.model).__module__.split(".")[0],
                model_id=type(request.model).__name__,
                prompt_bundle_version=self._prompts.version,
                prompt_digest=canonical_digest(system_content),
                input_digest=canonical_digest(input_shape),
                output_digest=canonical_digest(output_shape),
                input_tokens=input_tokens,
                output_tokens=output_tokens,
                latency_ms=latency_ms,
            )
        )
        return response
