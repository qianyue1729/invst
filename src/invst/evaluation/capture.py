"""In-memory capture of exact provider inputs for post-run leak scanning."""

from copy import deepcopy
from threading import RLock
from typing import Any

from langchain_core.callbacks import BaseCallbackHandler
from langchain_core.messages import BaseMessage


class ModelContextCapture(BaseCallbackHandler):
    """Capture model-visible messages in memory; reports contain findings, never raw prompts."""

    def __init__(self) -> None:
        self._contexts: list[dict[str, Any]] = []
        self._errors: list[BaseException] = []
        self._lock = RLock()

    def cursor(self) -> int:
        with self._lock:
            return len(self._contexts)

    def contexts_since(self, cursor: int) -> list[dict[str, Any]]:
        with self._lock:
            return deepcopy(self._contexts[cursor:])

    def errors(self) -> tuple[BaseException, ...]:
        with self._lock:
            return tuple(self._errors)

    def error_cursor(self) -> int:
        with self._lock:
            return len(self._errors)

    def errors_since(self, cursor: int) -> tuple[BaseException, ...]:
        with self._lock:
            return tuple(self._errors[cursor:])

    def on_chat_model_start(
        self,
        serialized: dict[str, Any],
        messages: list[list[BaseMessage]],
        **kwargs: Any,
    ) -> None:
        del serialized
        invocation = kwargs.get("invocation_params", {})
        tool_names: list[str] = []
        if isinstance(invocation, dict):
            for tool in invocation.get("tools", []) or []:
                if not isinstance(tool, dict):
                    continue
                function = tool.get("function", {})
                name = function.get("name") if isinstance(function, dict) else tool.get("name")
                if name:
                    tool_names.append(str(name))
        captured = {
            "messages": [
                {
                    "type": message.type,
                    "content": str(message.content),
                    "tool_calls": [
                        {
                            "name": str(call.get("name", "")),
                            "id": str(call.get("id", "")),
                        }
                        for call in (getattr(message, "tool_calls", None) or [])
                        if isinstance(call, dict)
                    ],
                }
                for batch in messages
                for message in batch
            ],
            "visible_tools": sorted(tool_names),
        }
        with self._lock:
            self._contexts.append(captured)

    def on_llm_error(self, error: BaseException, **kwargs: Any) -> None:
        del kwargs
        with self._lock:
            self._errors.append(error)
