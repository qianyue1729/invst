"""Local Deep Agents UI adapter contract."""

import asyncio
import json
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from langchain_core.messages import AIMessage, AIMessageChunk, HumanMessage, ToolMessage
from pydantic import SecretStr

from invst.adapters.postgres.repository import PostgresCanonicalRepository
from invst.app.alert_tracing_agent.runtime import ActivationRuntimeContext
from invst.application.ids import new_uuid7
from invst.contracts.enums import SopPhase
from invst.contracts.tools import GATEWAY_TOOLS_BY_PHASE, GatewayToolName
from invst.demo.dedale import DEDALE_SCENARIO_ID
from invst.demo.graph import (
    GatewayCompatibleChatOpenAI,
    OfflineDemoChatModel,
    _load_model,
    _remap_tool_kwargs,
    _restore_ai_message,
    build_demo_graph,
    graph,
)
from invst.demo.multiround import (
    DemoApprovedFixture,
    MultiRoundDemoPromptBundle,
    PublicDatasetDemoRuntime,
    _is_retryable_model_error,
)

PROJECT_ROOT = Path(__file__).resolve().parents[2]


def test_demo_fixture_switches_active_scenario_deployment(postgres_dsn: str) -> None:
    repository = PostgresCanonicalRepository(postgres_dsn)

    def fixture(strategy: str) -> DemoApprovedFixture:
        return DemoApprovedFixture(
            deployment_id=uuid4(),
            data_source_instance_id=uuid4(),
            capability_snapshot_id=uuid4(),
            asset_bundle_version_id=uuid4(),
            autonomy_policy_version_id=uuid4(),
            strategy_version_ref=strategy,
        )

    first = fixture("scenario-switch-first")
    second = fixture("scenario-switch-second")
    repository.seed_approved_fixture(first)
    repository.seed_approved_fixture(second)

    active = repository.active_approved_fixture()
    assert active is not None
    assert active["deployment_id"] == second.deployment_id

    repository.seed_approved_fixture(first)
    active = repository.active_approved_fixture()
    assert active is not None
    assert active["deployment_id"] == first.deployment_id


def test_demo_runtime_runs_frontier_driven_receipt_backed_deep_agent_rounds(
    postgres_dsn: str,
) -> None:
    runtime = PublicDatasetDemoRuntime(
        dsn=postgres_dsn,
        model=OfflineDemoChatModel(),
        provider_key="offlinedemochatmodel:invst-offline-demo",
        project_root=PROJECT_ROOT,
    )
    result = runtime.investigate(
        thread_id=f"demo-contract-{uuid4()}",
        user_question="trace the demo alert through multiple evidence rounds",
    )

    assert result.report.result.value == "SUCCEEDED"
    total_frontiers = runtime.gateway.total_frontiers
    assert 1 <= result.committed_rounds <= total_frontiers
    assert len(result.receipts) == result.committed_rounds
    assert result.activation_count == result.committed_rounds + 1
    assert result.model_invocations >= result.committed_rounds * 2 + 1
    assert result.model_evaluation["status"] == "PASS"
    assert result.model_evaluation["task_template_hits"] == []

    assert runtime.repository.count("invst_query.investigation_intent") >= result.committed_rounds
    assert runtime.repository.count("invst_query.intent_compile_record") >= result.committed_rounds
    assert runtime.repository.count("invst_core.evidence_review_batch") >= result.committed_rounds
    assert runtime.repository.count("invst_core.conclusion_candidate") >= 1
    assert runtime.repository.count("invst_core.conclusion_attempt") >= 1
    assert runtime.repository.count("invst_agent.model_invocation_audit") >= (
        result.model_invocations
    )
    case = runtime.repository.case_snapshot(result.case_id)
    tree = runtime.repository.investigation_tree_at_commit(
        result.case_id, case["current_commit_id"]
    )
    assert tree["contract_version"] == "investigation-tree.v1"
    assert len(tree["completed_rounds"]) == result.committed_rounds
    assert tree["branches"]
    assert tree["gaps"]
    action_rows = [
        row
        for row in runtime.repository.rows("invst_query.query_action")
        if row["case_id"] == result.case_id
    ]
    assert all(len(row["budget_reservation_refs_json"]) == 16 for row in action_rows)
    budget_accounts = runtime.repository.rows("invst_query.budget_account")
    assert {row["scope_type"] for row in budget_accounts} >= {
        "DEPLOYMENT",
        "CASE",
        "ROUND",
        "ACTION",
        "ACTIVATION",
    }
    assert {row["resource"] for row in budget_accounts} >= {"TOKENS", "WALL_TIME_MS"}

    class UnusedStateProvider:
        def load(self, case_id: Any) -> Any:
            raise AssertionError(f"state provider must not be used for raw read: {case_id}")

    receipt = result.receipts[0]
    raw_access_before = [
        row
        for row in runtime.repository.rows("invst_audit.raw_evidence_access")
        if row["case_id"] == result.case_id
    ]
    runtime.gateway.read_raw_fragment(
        {
            "receipt_id": str(receipt["receipt_id"]),
            "record_selectors": [receipt["record_index"][0]["record_selector"]],
            "field_paths": ["$.summary"],
            "purpose": "NORMALIZE_EVENT",
        },
        ActivationRuntimeContext(
            result.case_id,
            new_uuid7(),
            UnusedStateProvider(),
            1,
            1,
            1000,
        ),
    )
    raw_access = [
        row
        for row in runtime.repository.rows("invst_audit.raw_evidence_access")
        if row["case_id"] == result.case_id
    ]
    assert len(raw_access) == len(raw_access_before) + 1
    assert {row["result"] for row in raw_access} == {"ALLOWED"}
    denied = runtime.gateway.read_raw_fragment(
        {
            "receipt_id": str(receipt["receipt_id"]),
            "record_selectors": ["record"],
            "field_paths": ["$.summary"],
            "purpose": "NORMALIZE_EVENT",
        },
        ActivationRuntimeContext(
            result.case_id,
            new_uuid7(),
            UnusedStateProvider(),
            1,
            1,
            1000,
        ),
    )
    assert denied["error"]["code"] == "INVALID_RECORD_SELECTOR"
    assert denied["valid_record_selectors"] == [
        item["record_selector"] for item in receipt["record_index"]
    ]
    raw_access = [
        row
        for row in runtime.repository.rows("invst_audit.raw_evidence_access")
        if row["case_id"] == result.case_id
    ]
    assert {row["result"] for row in raw_access} == {"ALLOWED", "DENIED"}
    assert (
        sum(item.startswith("worker:ROUND_BARRIER") for item in result.phase_trace)
        == result.committed_rounds
    )
    assert "/investigation/multiround-trace.json" in runtime.ui_files(result)


def test_dedale_case_is_discovered_only_from_real_partition_queries(
    postgres_dsn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    manifest = (
        PROJECT_ROOT
        / ".demo"
        / "datasets"
        / DEDALE_SCENARIO_ID
        / "partitioned"
        / "manifest.json"
    )
    if not manifest.is_file():
        pytest.skip("local DEDALE partitions are not installed")
    monkeypatch.setenv("INVST_DEMO_SCENARIO", DEDALE_SCENARIO_ID)
    monkeypatch.setenv("INVST_DEDALE_SCAN_BYTES", str(64 * 1024 * 1024))
    runtime = PublicDatasetDemoRuntime(
        dsn=postgres_dsn,
        model=OfflineDemoChatModel(),
        provider_key="offlinedemochatmodel:invst-offline-demo",
        project_root=PROJECT_ROOT,
    )

    result = runtime.investigate(
        thread_id=f"dedale-real-query-{uuid4()}",
        user_question="reconstruct the CLIENT1 to internalserver transfer path from raw logs",
    )

    assert result.report.result.value == "SUCCEEDED"
    assert [item.display_value for item in result.report.main_path.entities] == [
        "CLIENT1.breach.local",
        "ssh.exe",
        "172.16.0.2",
        "INTERNALSERVER",
        "scp",
    ]
    assert result.committed_rounds == 3
    assert len(runtime.readonly_provider.scan_history) == 3
    first_filters = runtime.readonly_provider.scan_history[0]["filters"]
    assert all(
        first_filters[name]
        for name in ("hosts", "ips", "processes", "usernames", "event_types")
    )
    actions = [
        row
        for row in runtime.repository.rows("invst_query.query_action")
        if row["case_id"] == result.case_id
    ]
    assert len(actions) == 3
    assert all("field_query" in row["query_plan_json"]["arguments"] for row in actions)
    assert all("dataset_round" not in row["query_plan_json"]["arguments"] for row in actions)

    returned_refs: set[str] = set()
    rendered_records = ""
    for receipt in result.receipts:
        records = json.loads(
            runtime.object_store.get_internal(str(receipt["internal_object_locator"]))
        )
        assert records
        returned_refs.update(str(item["observation_ref"]) for item in records)
        rendered_records += json.dumps(records, ensure_ascii=False).lower()
    assert returned_refs == set(runtime.dataset.conclusion["fact_refs"])
    assert "fact:dedale:" not in rendered_records
    assert "malicious_events_class" not in rendered_records
    assert '"attack_step"' not in rendered_records
    assert '"tactic"' not in rendered_records
    assert '"technique"' not in rendered_records
    assert '"label"' not in rendered_records
    public_files = json.dumps(runtime.ui_files(result), ensure_ascii=False)
    assert all(ref not in public_files for ref in returned_refs)


def test_demo_graph_streams_each_outer_investigation_step(postgres_dsn: str) -> None:
    runtime = PublicDatasetDemoRuntime(
        dsn=postgres_dsn,
        model=OfflineDemoChatModel(),
        provider_key="offlinedemochatmodel:invst-offline-demo",
        project_root=PROJECT_ROOT,
    )
    observable_graph = build_demo_graph(runtime_override=runtime)

    async def collect_updates() -> list[dict[str, Any]]:
        return [
            update
            async for update in observable_graph.astream(
                {
                    "messages": [
                        {
                            "type": "human",
                            "content": (
                                "trace the demo alert and expose every durable investigation step"
                            ),
                        }
                    ]
                },
                config={"configurable": {"thread_id": f"observable-demo-{uuid4()}"}},
                stream_mode="updates",
            )
        ]

    updates = asyncio.run(collect_updates())
    node_names = [next(iter(update)) for update in updates]

    expected_node_names = ["start_investigation"]
    for _ in range(runtime.gateway.total_frontiers):
        expected_node_names.extend(["run_activation", "run_worker"])
    expected_node_names.extend(["run_activation", "finalize_report"])
    assert node_names == expected_node_names
    progress = [
        event
        for update in updates
        for output in update.values()
        for event in output.get("progress", [])
    ]
    expected_progress_kinds = ["CASE_STARTED"]
    for _ in range(runtime.gateway.total_frontiers):
        expected_progress_kinds.extend(["ACTIVATION_YIELDED", "RECEIPT_STORED"])
    expected_progress_kinds.extend(["ACTIVATION_TERMINAL", "REPORT_READY"])
    assert [event["kind"] for event in progress] == expected_progress_kinds
    rendered = json.dumps(updates, default=str)
    assert "internal_object_locator" not in rendered
    assert "wrapped_dek" not in rendered
    final = updates[-1]["finalize_report"]
    assert len(final["files"]) == 4
    assert all(todo["status"] == "completed" for todo in final["todos"])


def test_query_action_owns_multiscope_budget_reservations_before_worker(
    postgres_dsn: str,
) -> None:
    runtime = PublicDatasetDemoRuntime(
        dsn=postgres_dsn,
        model=OfflineDemoChatModel(),
        provider_key="offlinedemochatmodel:invst-offline-demo",
        project_root=PROJECT_ROOT,
    )
    started = runtime.start_investigation(
        thread_id=f"budget-before-worker-{uuid4()}",
        user_question="create the first unknown-evidence query action",
    )

    progress = runtime.run_activation_step(case_id=started.case_id, activation_no=1)

    assert progress.next_step == "worker"
    actions = [
        row
        for row in runtime.repository.rows("invst_query.query_action")
        if row["case_id"] == started.case_id
    ]
    assert len(actions) == 1
    action = actions[0]
    assert action["state"] == "READY"
    reservations = action["budget_reservation_refs_json"]
    assert len(reservations) == 16
    assert {item["scope_type"] for item in reservations} == {
        "DEPLOYMENT",
        "CASE",
        "ROUND",
        "ACTION",
    }
    assert {item["resource"] for item in reservations} == {
        "CALLS",
        "ROWS",
        "BYTES",
        "COST_UNITS",
    }
    attempts = [
        row
        for row in runtime.repository.rows("invst_query.query_attempt")
        if row["action_id"] == action["action_id"]
    ]
    assert attempts == []


def test_demo_authority_is_read_only_and_langgraph_id_is_stable() -> None:
    assert GatewayToolName.SUBMIT_INVESTIGATION_INTENTS in GATEWAY_TOOLS_BY_PHASE[SopPhase.PLANNING]
    assert GatewayToolName.SUBMIT_EVIDENCE_REVIEW in GATEWAY_TOOLS_BY_PHASE[SopPhase.REVIEWING]
    assert (
        GatewayToolName.SUBMIT_CONCLUSION_CANDIDATE in GATEWAY_TOOLS_BY_PHASE[SopPhase.CONCLUDING]
    )
    assert graph.checkpointer is None
    assert set(graph.get_graph().nodes) >= {
        "start_investigation",
        "run_activation",
        "run_worker",
        "finalize_report",
    }
    config = json.loads((PROJECT_ROOT / "langgraph.json").read_text(encoding="utf-8"))
    assert config["dependencies"] == ["."]
    assert config["env"] == ".env"
    assert config["graphs"] == {"alert_tracing": "./src/invst/demo/graph.py:graph"}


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
    assert model.streaming is False
    assert model.max_tokens == 1024


def test_deepseek_streaming_can_be_enabled_explicitly(monkeypatch: pytest.MonkeyPatch) -> None:
    settings = {
        "INVST_DEMO_MODE": "deepseek",
        "DEEPSEEK_BASE_URL": "https://example.invalid/v1",
        "DEEPSEEK_API_KEY": "test-only",
        "DEEPSEEK_MODEL": "deepseek-test",
        "DEEPSEEK_STREAMING": "true",
    }
    for key, value in settings.items():
        monkeypatch.setenv(key, value)

    model, _profile_key = _load_model()

    assert isinstance(model, GatewayCompatibleChatOpenAI)
    assert model.streaming is True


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


def test_deepseek_reasoning_content_round_trips_between_tool_calls() -> None:
    model = GatewayCompatibleChatOpenAI(
        model="deepseek-thinking-test",
        api_key=SecretStr("test-only"),
        base_url="https://example.invalid/v1",
    )
    generation = model._convert_chunk_to_generation_chunk(
        {
            "choices": [
                {
                    "delta": {
                        "role": "assistant",
                        "content": None,
                        "reasoning_content": "provider reasoning token",
                    },
                    "finish_reason": None,
                }
            ]
        },
        AIMessageChunk,
        None,
    )

    assert generation is not None
    assert generation.message.additional_kwargs["reasoning_content"] == ("provider reasoning token")
    prior = AIMessage(
        content="",
        additional_kwargs={"reasoning_content": "provider reasoning token"},
        tool_calls=[
            {
                "name": "gateway.submit_investigation_intents",
                "args": {},
                "id": "call-1",
                "type": "tool_call",
            }
        ],
    )
    payload = model._get_request_payload(
        [
            HumanMessage(content="investigate"),
            prior,
            ToolMessage(content="{}", tool_call_id="call-1"),
        ]
    )

    assert payload["messages"][1]["reasoning_content"] == "provider reasoning token"


def test_only_retryable_provider_failures_become_model_retry_wakeups() -> None:
    internal_server_error = type("InternalServerError", (Exception,), {})
    activation_final_missing = type("ActivationFinalMissing", (Exception,), {})
    bad_request_error = type("BadRequestError", (Exception,), {})

    assert _is_retryable_model_error(internal_server_error("temporary 502"))
    assert _is_retryable_model_error(activation_final_missing("missing structured response"))
    assert not _is_retryable_model_error(bad_request_error("invalid contract"))


def test_multiround_prompt_requires_receipts_wakeups_and_frontier_loop() -> None:
    prompt = MultiRoundDemoPromptBundle.load().system_prompt(SopPhase.PLANNING, "{}")

    assert "LOCAL UNKNOWN-EVIDENCE DATASET DEMO" in prompt
    assert "QueryAction/QueryAttempt/Receipt" in prompt
    assert "next best evidence Intent" in prompt
    assert "durable WakeupEvent" in prompt
    assert (
        "never supplies an Intent, evidence candidate, path, summary, or conclusion template"
        in prompt
    )
