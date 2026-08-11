"""Local Deep Agents UI adapter contract."""

import json
import os
from pathlib import Path
from uuid import uuid4

import pytest
from langchain_core.messages import AIMessage

from invst.contracts.enums import SopPhase
from invst.contracts.tools import GATEWAY_TOOLS_BY_PHASE, GatewayToolName
from invst.demo.graph import (
    GatewayCompatibleChatOpenAI,
    OfflineDemoChatModel,
    _load_model,
    _remap_tool_kwargs,
    _restore_ai_message,
    graph,
)
from invst.demo.multiround import MultiRoundDemoPromptBundle, PublicDatasetDemoRuntime

PROJECT_ROOT = Path(__file__).resolve().parents[2]


def test_demo_runtime_runs_two_receipt_backed_deep_agent_rounds() -> None:
    dsn = os.getenv("INVST_TEST_POSTGRES_DSN")
    if not dsn:
        pytest.skip("INVST_TEST_POSTGRES_DSN is not configured")
    runtime = PublicDatasetDemoRuntime(
        dsn=dsn,
        model=OfflineDemoChatModel(),
        provider_key="offlinedemochatmodel:invst-offline-demo",
        project_root=PROJECT_ROOT,
    )
    result = runtime.investigate(
        thread_id=f"demo-contract-{uuid4()}",
        user_question="trace the demo alert through multiple evidence rounds",
    )

    assert result.report.result.value == "SUCCEEDED"
    assert result.committed_rounds == 2
    assert len(result.receipts) == 2
    assert result.activation_count == 3
    assert result.model_invocations >= 7
    assert sum(item.startswith("worker:ROUND_BARRIER") for item in result.phase_trace) == 2
    assert "/investigation/multiround-trace.json" in runtime.ui_files(result)


def test_demo_authority_is_read_only_and_langgraph_id_is_stable() -> None:
    assert GatewayToolName.SUBMIT_INVESTIGATION_INTENTS in GATEWAY_TOOLS_BY_PHASE[
        SopPhase.PLANNING
    ]
    assert GatewayToolName.SUBMIT_EVIDENCE_REVIEW in GATEWAY_TOOLS_BY_PHASE[
        SopPhase.REVIEWING
    ]
    assert GatewayToolName.SUBMIT_CONCLUSION_CANDIDATE in GATEWAY_TOOLS_BY_PHASE[
        SopPhase.CONCLUDING
    ]
    assert graph.checkpointer is None
    config = json.loads((PROJECT_ROOT / "langgraph.json").read_text(encoding="utf-8"))
    assert config["dependencies"] == ["."]
    assert config["env"] == ".env"
    assert config["graphs"] == {
        "alert_tracing": "./src/invst/demo/graph.py:graph"
    }


def test_auto_mode_loads_deepseek_compatible_provider_without_network(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = {
        "INVST_DEMO_MODE": "auto",
        "LLM_PROVIDER": "deepseek",
        "DEEPSEEK_BASE_URL": "https://example.invalid/v1",
        "DEEPSEEK_API_KEY": "test-only",
        "DEEPSEEK_MODEL": "deepseek-test",
        "DEEPSEEK_MAX_TOKENS": "1024",
        "DEEPSEEK_TIMEOUT": "30",
        "DEEPSEEK_MAX_RETRIES": "0",
        "DEEPSEEK_VERIFY_TLS": "true",
    }
    for key, value in settings.items():
        monkeypatch.setenv(key, value)

    model, profile_key = _load_model()

    assert isinstance(model, GatewayCompatibleChatOpenAI)
    assert profile_key == "openai:deepseek-test"
    assert model.streaming is True
    assert model.max_tokens == 1024


def test_dotted_gateway_tool_name_round_trips_through_wire_codec() -> None:
    original_name = GatewayToolName.GET_CASE_SNAPSHOT.value
    wire_name = "gateway_get_case_snapshot"
    remapped, reverse = _remap_tool_kwargs(
        {"tools": [{"type": "function", "function": {"name": original_name}}]}
    )

    assert remapped["tools"][0]["function"]["name"] == wire_name
    assert reverse == {wire_name: original_name}

    restored = _restore_ai_message(
        AIMessage(
            content="",
            tool_calls=[{"name": wire_name, "args": {}, "id": "call-1", "type": "tool_call"}],
        ),
        reverse,
    )
    assert isinstance(restored, AIMessage)
    assert restored.tool_calls[0]["name"] == original_name


def test_multiround_prompt_requires_receipts_wakeups_and_two_rounds() -> None:
    prompt = MultiRoundDemoPromptBundle.load().system_prompt(SopPhase.PLANNING, "{}")

    assert "LOCAL MULTI-ROUND DATASET DEMO" in prompt
    assert "QueryAction/QueryAttempt/Receipt" in prompt
    assert "two evidence rounds" in prompt
    assert "durable WakeupEvent" in prompt
