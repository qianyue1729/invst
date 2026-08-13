"""Schema snapshot and model-visible capability checks."""

from collections.abc import Mapping
from typing import Any

from invst.contracts.autonomy import (
    CaseEvent,
    EvaluationRun,
    EvaluationValidity,
    FrozenProviderQueryPlan,
    IntentCompilationResult,
    ProviderAlertDescriptor,
    ProviderBaselineVersion,
)
from invst.contracts.enums import SopPhase
from invst.contracts.export import check_snapshots
from invst.contracts.skills import FrontierPlanningOutput
from invst.contracts.tools import GATEWAY_TOOLS_BY_PHASE, GatewayToolName, SupervisorToolName


def property_names(value: Any) -> set[str]:
    if isinstance(value, Mapping):
        names = set(value.get("properties", {}).keys())
        for child in value.values():
            names.update(property_names(child))
        return names
    if isinstance(value, list):
        names: set[str] = set()
        for child in value:
            names.update(property_names(child))
        return names
    return set()


def test_snapshots_are_current() -> None:
    assert check_snapshots() == []


def test_supervisor_tool_surface_is_exact() -> None:
    assert {item.value for item in SupervisorToolName} == {
        "start_alert_tracing",
        "check_alert_tracing",
        "list_alert_tracing",
        "get_alert_tracing_report",
    }


def test_non_model_phases_have_no_gateway_tools() -> None:
    assert GATEWAY_TOOLS_BY_PHASE[SopPhase.QUERYING] == frozenset()
    assert GATEWAY_TOOLS_BY_PHASE[SopPhase.VERIFYING] == frozenset()
    assert GATEWAY_TOOLS_BY_PHASE[SopPhase.TERMINAL] == frozenset()


def test_planning_tool_surface_matches_contract() -> None:
    assert GATEWAY_TOOLS_BY_PHASE[SopPhase.PLANNING] == {
        GatewayToolName.GET_CASE_SNAPSHOT,
        GatewayToolName.READ_EVIDENCE_SUBGRAPH,
        GatewayToolName.SUBMIT_INVESTIGATION_INTENTS,
        GatewayToolName.REQUEST_CONCLUSION,
    }


def test_intent_schema_has_no_platform_query_mechanism_fields() -> None:
    fields = property_names(FrontierPlanningOutput.model_json_schema())
    forbidden = {
        "platform",
        "mcp",
        "tool",
        "query",
        "template",
        "sql",
        "dsl",
        "field_name",
        "parameter",
    }
    assert fields.isdisjoint(forbidden)


def test_provider_backed_schema_surface_has_no_prearranged_investigation_fields() -> None:
    forbidden = {
        "curated_frontier",
        "dataset_round",
        "evidence_frontier",
        "evidence_round",
        "expected_observation_ref",
        "ground_truth",
        "hidden_path",
        "offline_fallback",
        "precompiled_query",
        "query_template",
    }
    models = (
        ProviderAlertDescriptor,
        ProviderBaselineVersion,
        FrozenProviderQueryPlan,
        IntentCompilationResult,
        EvaluationRun,
        EvaluationValidity,
        CaseEvent,
    )
    for model in models:
        assert property_names(model.model_json_schema()).isdisjoint(forbidden)


def test_case_event_schema_has_no_raw_or_reasoning_payload() -> None:
    fields = property_names(CaseEvent.model_json_schema())
    assert fields.isdisjoint(
        {
            "content_json_string",
            "raw_content",
            "raw_payload",
            "reasoning",
            "reasoning_content",
            "messages",
            "payload",
        }
    )
