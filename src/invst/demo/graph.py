# pyright: reportIncompatibleMethodOverride=false
"""LangGraph Agent Server adapter for the archived Deep Agents debug UI.

The production harness operates on one host-owned activation at a time.  This
module supplies the small thread-to-activation adapter required by the generic
LangGraph UI without widening the production agent's authority.
"""

import copy
import json
import os
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any
from uuid import uuid4

import httpx
from langchain_core.callbacks import CallbackManagerForLLMRun
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, SystemMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from langchain_core.runnables import Runnable, RunnableConfig, RunnableLambda
from langchain_core.tools import BaseTool
from langchain_core.utils.function_calling import convert_to_openai_tool
from langchain_openai import ChatOpenAI
from langgraph.graph import END, START, MessagesState, StateGraph

from invst.contracts.tools import GatewayToolName
from invst.demo.multiround import PublicDatasetDemoRuntime


class DemoState(MessagesState):
    """State fields consumed by deep-agents-ui."""

    files: dict[str, str]
    todos: list[dict[str, Any]]


class OfflineDemoChatModel(BaseChatModel):
    """Credential-free scripted model that exercises the real multi-round harness."""

    model_name: str = "invst-offline-demo"
    bound_tools: tuple[dict[str, Any], ...] = ()

    @property
    def _llm_type(self) -> str:
        return "invst-offline-demo"

    @property
    def _identifying_params(self) -> dict[str, Any]:
        return {"model_name": self.model_name}

    def bind_tools(
        self,
        tools: Sequence[dict[str, Any] | type | Any],
        *,
        tool_choice: str | None = None,
        **kwargs: Any,
    ) -> BaseChatModel:
        del tool_choice, kwargs
        formatted = tuple(convert_to_openai_tool(tool) for tool in tools)
        return self.model_copy(update={"bound_tools": formatted})

    def _generate(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: CallbackManagerForLLMRun | None = None,
        **kwargs: Any,
    ) -> ChatResult:
        del stop, run_manager, kwargs
        tool_names = {
            str(item.get("function", {}).get("name")): item for item in self.bound_tools
        }
        system = next(
            (
                str(message.content)
                for message in reversed(messages)
                if isinstance(message, SystemMessage)
            ),
            "",
        )
        payload = self._latest_control_payload(messages)
        if "HOST ACTIVATION FINALIZATION" in system:
            response_tool = next(
                (name for name in tool_names if name and not name.startswith("gateway.")),
                "ActivationFinal",
            )
            envelope = self._runtime_envelope(system)
            directive = "TERMINAL" if "TERMINAL:" in system else "YIELDED"
            args = {
                "contract_version": "activation-final.v1",
                "activation_id": envelope["activation_id"],
                "observed_state_version": envelope["state_version"],
                "disposition": directive,
                "reason_code": (
                    "CONCLUSION_VERIFIED" if directive == "TERMINAL" else "WAITING_EXTERNAL"
                ),
                "working_summary": {
                    "objective": "complete the bounded public-dataset investigation",
                    "selected_frontier_refs": [],
                    "pending_semantic_action": None,
                    "canonical_refs": [envelope["commit_id"]],
                },
            }
            return self._tool_result(response_tool, args)
        if "evidence_review_template" in payload:
            return self._tool_result(
                GatewayToolName.SUBMIT_EVIDENCE_REVIEW.value,
                payload["evidence_review_template"],
            )
        action = payload.get("action_template")
        if isinstance(action, dict):
            name = (
                GatewayToolName.REQUEST_CONCLUSION.value
                if action.get("decision") == "REQUEST_CONCLUSION"
                else GatewayToolName.SUBMIT_INVESTIGATION_INTENTS.value
            )
            return self._tool_result(name, action)
        conclusion = payload.get("conclusion_candidate_template")
        if isinstance(conclusion, dict):
            return self._tool_result(
                GatewayToolName.SUBMIT_CONCLUSION_CANDIDATE.value,
                conclusion,
            )
        return ChatResult(
            generations=[
                ChatGeneration(
                    message=AIMessage(
                        content=(
                            "Offline multi-round model could not find a trusted action template."
                        )
                    )
                )
            ]
        )

    @staticmethod
    def _latest_control_payload(messages: list[BaseMessage]) -> dict[str, Any]:
        for message in reversed(messages):
            content = str(message.content)
            if isinstance(message, ToolMessage):
                try:
                    value = json.loads(content)
                except json.JSONDecodeError:
                    continue
                if isinstance(value, dict) and any(
                    key in value
                    for key in (
                        "action_template",
                        "evidence_review_template",
                        "conclusion_candidate_template",
                    )
                ):
                    return value
            if isinstance(message, HumanMessage) and "TRUSTED_DEMO_TASK=" in content:
                raw = content.split("TRUSTED_DEMO_TASK=", maxsplit=1)[1]
                value = json.loads(raw)
                if isinstance(value, dict):
                    return value
        return {}

    @staticmethod
    def _runtime_envelope(system: str) -> dict[str, Any]:
        marker = "RUNTIME ENVELOPE (trusted host control)\n"
        raw = system.split(marker, maxsplit=1)[1].split("\n\n", maxsplit=1)[0]
        value = json.loads(raw)
        if not isinstance(value, dict):
            raise TypeError("runtime envelope must be an object")
        return value

    @staticmethod
    def _tool_result(name: str, args: dict[str, Any]) -> ChatResult:
        message = AIMessage(
            content="",
            tool_calls=[
                {
                    "name": name,
                    "args": args,
                    "id": f"offline-{uuid4()}",
                    "type": "tool_call",
                }
            ],
        )
        return ChatResult(generations=[ChatGeneration(message=message)])


def _wire_tool_name(name: str) -> str:
    return name.replace(".", "_")


def _remap_tool_kwargs(kwargs: dict[str, Any]) -> tuple[dict[str, Any], dict[str, str]]:
    updated = dict(kwargs)
    tools = updated.get("tools")
    if not isinstance(tools, list):
        return updated, {}

    remapped_tools = copy.deepcopy(tools)
    reverse: dict[str, str] = {}
    for tool in remapped_tools:
        if not isinstance(tool, dict):
            continue
        function = tool.get("function")
        if not isinstance(function, dict):
            continue
        original = function.get("name")
        if not isinstance(original, str):
            continue
        wire_name = _wire_tool_name(original)
        previous = reverse.get(wire_name)
        if previous is not None and previous != original:
            raise RuntimeError(f"Tool wire-name collision: {previous!r} and {original!r}")
        function["name"] = wire_name
        reverse[wire_name] = original
    updated["tools"] = remapped_tools

    tool_choice = copy.deepcopy(updated.get("tool_choice"))
    if isinstance(tool_choice, dict):
        choice_function = tool_choice.get("function")
        if isinstance(choice_function, dict) and isinstance(choice_function.get("name"), str):
            choice_function["name"] = _wire_tool_name(choice_function["name"])
            updated["tool_choice"] = tool_choice
    elif isinstance(tool_choice, str) and tool_choice not in {"auto", "none", "required"}:
        updated["tool_choice"] = _wire_tool_name(tool_choice)
    return updated, reverse


def _restore_ai_message(message: BaseMessage, reverse: dict[str, str]) -> BaseMessage:
    if not isinstance(message, AIMessage) or not reverse:
        return message

    tool_calls = [
        {**tool_call, "name": reverse.get(tool_call["name"], tool_call["name"])}
        for tool_call in message.tool_calls
    ]
    invalid_tool_calls = []
    for tool_call in message.invalid_tool_calls:
        name = tool_call.get("name")
        restored_name = reverse.get(name, name) if isinstance(name, str) else name
        invalid_tool_calls.append({**tool_call, "name": restored_name})
    additional_kwargs = copy.deepcopy(message.additional_kwargs)
    raw_tool_calls = additional_kwargs.get("tool_calls")
    if isinstance(raw_tool_calls, list):
        for raw_tool_call in raw_tool_calls:
            if not isinstance(raw_tool_call, dict):
                continue
            function = raw_tool_call.get("function")
            if not isinstance(function, dict):
                continue
            name = function.get("name")
            if isinstance(name, str):
                function["name"] = reverse.get(name, name)
    return message.model_copy(
        update={
            "tool_calls": tool_calls,
            "invalid_tool_calls": invalid_tool_calls,
            "additional_kwargs": additional_kwargs,
        }
    )


def _restore_chat_result(result: ChatResult, reverse: dict[str, str]) -> ChatResult:
    generations = [
        generation.model_copy(
            update={"message": _restore_ai_message(generation.message, reverse)}
        )
        for generation in result.generations
    ]
    return result.model_copy(update={"generations": generations})


class GatewayCompatibleChatOpenAI(ChatOpenAI):
    """OpenAI client that preserves dotted Gateway names behind a wire-safe codec."""

    def bind_tools(
        self,
        tools: Sequence[dict[str, Any] | type | Callable[..., Any] | BaseTool],
        *,
        tool_choice: dict[str, Any] | str | bool | None = None,
        strict: bool | None = None,
        parallel_tool_calls: bool | None = None,
        response_format: dict[str, Any] | type | None = None,
        **kwargs: Any,
    ) -> Runnable[Any, AIMessage]:
        formatted_tools = [convert_to_openai_tool(tool, strict=strict) for tool in tools]
        remapped, reverse = _remap_tool_kwargs(
            {"tools": formatted_tools, "tool_choice": tool_choice}
        )
        bound = super().bind_tools(
            remapped["tools"],
            tool_choice=remapped.get("tool_choice"),
            strict=strict,
            parallel_tool_calls=parallel_tool_calls,
            response_format=response_format,
            **kwargs,
        )

        def restore(message: AIMessage) -> AIMessage:
            restored = _restore_ai_message(message, reverse)
            if not isinstance(restored, AIMessage):
                raise TypeError("bound chat model returned a non-AI message")
            return restored

        return bound | RunnableLambda(restore)


def _load_model() -> tuple[BaseChatModel, str]:
    mode = os.getenv("INVST_DEMO_MODE", "auto").strip().lower()
    if mode == "auto":
        mode = os.getenv("LLM_PROVIDER", "offline").strip().lower()
    if mode == "offline":
        return OfflineDemoChatModel(), "offlinedemochatmodel:invst-offline-demo"
    if mode == "deepseek":
        return _load_deepseek_model()
    if mode != "openai":
        raise RuntimeError(
            "INVST_DEMO_MODE/LLM_PROVIDER must resolve to offline, deepseek, or openai"
        )

    model_name = os.getenv("INVST_DEMO_MODEL", "").strip()
    if not model_name:
        raise RuntimeError("INVST_DEMO_MODEL is required when INVST_DEMO_MODE=openai")
    if not os.getenv("OPENAI_API_KEY", "").strip():
        raise RuntimeError("OPENAI_API_KEY is required when INVST_DEMO_MODE=openai")

    options: dict[str, Any] = {"model": model_name, "temperature": 0}
    base_url = os.getenv("INVST_DEMO_OPENAI_BASE_URL", "").strip()
    if base_url:
        options["base_url"] = base_url
    return GatewayCompatibleChatOpenAI(**options), f"openai:{model_name}"


def _required_env(name: str) -> str:
    value = os.getenv(name, "").strip()
    if not value:
        raise RuntimeError(f"{name} is required for the configured model provider")
    return value


def _integer_env(name: str, default: int, *, minimum: int = 0) -> int:
    raw = os.getenv(name, "").strip()
    if not raw:
        return default
    try:
        value = int(raw)
    except ValueError as error:
        raise RuntimeError(f"{name} must be an integer") from error
    if value < minimum:
        raise RuntimeError(f"{name} must be at least {minimum}")
    return value


def _float_env(name: str, default: float, *, minimum: float = 0) -> float:
    raw = os.getenv(name, "").strip()
    if not raw:
        return default
    try:
        value = float(raw)
    except ValueError as error:
        raise RuntimeError(f"{name} must be numeric") from error
    if value < minimum:
        raise RuntimeError(f"{name} must be at least {minimum}")
    return value


def _boolean_env(name: str, default: bool) -> bool:
    raw = os.getenv(name, "").strip().lower()
    if not raw:
        return default
    if raw in {"1", "true", "yes", "on"}:
        return True
    if raw in {"0", "false", "no", "off"}:
        return False
    raise RuntimeError(f"{name} must be a boolean")


def _load_deepseek_model() -> tuple[BaseChatModel, str]:
    model_name = _required_env("DEEPSEEK_MODEL")
    provider_max_tokens = _integer_env("DEEPSEEK_MAX_TOKENS", 8192, minimum=1)
    demo_max_tokens = _integer_env("INVST_DEMO_MAX_OUTPUT_TOKENS", 4096, minimum=1)
    options: dict[str, Any] = {
        "model": model_name,
        "api_key": _required_env("DEEPSEEK_API_KEY"),
        "base_url": _required_env("DEEPSEEK_BASE_URL"),
        "max_tokens": min(provider_max_tokens, demo_max_tokens),
        "timeout": _float_env("DEEPSEEK_TIMEOUT", 120, minimum=1),
        "max_retries": _integer_env("DEEPSEEK_MAX_RETRIES", 2),
        "streaming": True,
    }
    if not _boolean_env("DEEPSEEK_VERIFY_TLS", True):
        options["http_client"] = httpx.Client(verify=False)
        options["http_async_client"] = httpx.AsyncClient(verify=False)
    return GatewayCompatibleChatOpenAI(**options), f"openai:{model_name}"


def _thread_id(config: RunnableConfig) -> str:
    configurable = config.get("configurable", {})
    value = configurable.get("thread_id", "local-demo")
    return str(value)


def build_demo_graph() -> Any:
    model, provider_key = _load_model()
    runtime: PublicDatasetDemoRuntime | None = None

    def run_activation(state: DemoState, config: RunnableConfig) -> dict[str, Any]:
        nonlocal runtime
        if runtime is None:
            runtime = PublicDatasetDemoRuntime.from_environment(
                model=model,
                provider_key=provider_key,
                project_root=Path(__file__).resolve().parents[3],
            )
        thread_id = _thread_id(config)
        input_messages = list(state.get("messages", []))
        latest = next(
            (message for message in reversed(input_messages) if isinstance(message, HumanMessage)),
            None,
        )
        question = str(latest.content) if latest is not None else "Investigate Example Service"
        result = runtime.investigate(thread_id=thread_id, user_question=question)
        return {
            "messages": [AIMessage(content=runtime.format_report(result))],
            "files": runtime.ui_files(result),
            "todos": [],
        }

    builder = StateGraph(DemoState)
    builder.add_node("run_activation", run_activation)
    builder.add_edge(START, "run_activation")
    builder.add_edge("run_activation", END)
    return builder.compile()


graph = build_demo_graph()
