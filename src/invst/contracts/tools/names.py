"""Exact model-visible tool registry; backend planes are intentionally absent."""

from enum import StrEnum

from invst.contracts.enums import AllowedAction, SopPhase


class SupervisorToolName(StrEnum):
    START_ALERT_TRACING = "start_alert_tracing"
    CHECK_ALERT_TRACING = "check_alert_tracing"
    LIST_ALERT_TRACING = "list_alert_tracing"
    GET_ALERT_TRACING_REPORT = "get_alert_tracing_report"


class GatewayToolName(StrEnum):
    GET_CASE_SNAPSHOT = "gateway.get_case_snapshot"
    READ_EVIDENCE_SUBGRAPH = "gateway.read_evidence_subgraph"
    READ_RAW_EVIDENCE_FRAGMENT = "gateway.read_raw_evidence_fragment"
    GET_CAPABILITY_SCHEMA = "gateway.get_capability_schema"
    COMPARE_CAPABILITY_SCHEMA = "gateway.compare_capability_schema"
    GET_ASSET_SEMANTICS = "gateway.get_asset_semantics"
    SUBMIT_ADAPTATION_CANDIDATE = "gateway.submit_adaptation_candidate"
    SUBMIT_INVESTIGATION_INTENTS = "gateway.submit_investigation_intents"
    REQUEST_CONCLUSION = "gateway.request_conclusion"
    SUBMIT_EVIDENCE_REVIEW = "gateway.submit_evidence_review"
    SUBMIT_CONCLUSION_CANDIDATE = "gateway.submit_conclusion_candidate"


GATEWAY_ACTION_BY_TOOL: dict[GatewayToolName, AllowedAction] = {
    GatewayToolName.GET_CASE_SNAPSHOT: AllowedAction.READ_CASE_SNAPSHOT,
    GatewayToolName.READ_EVIDENCE_SUBGRAPH: AllowedAction.READ_EVIDENCE_SUBGRAPH,
    GatewayToolName.READ_RAW_EVIDENCE_FRAGMENT: AllowedAction.READ_RAW_FRAGMENT,
    GatewayToolName.GET_CAPABILITY_SCHEMA: AllowedAction.READ_CAPABILITY_SCHEMA,
    GatewayToolName.COMPARE_CAPABILITY_SCHEMA: AllowedAction.COMPARE_CAPABILITY_SCHEMA,
    GatewayToolName.GET_ASSET_SEMANTICS: AllowedAction.READ_ASSET_SEMANTICS,
    GatewayToolName.SUBMIT_ADAPTATION_CANDIDATE: AllowedAction.SUBMIT_ADAPTATION_CANDIDATE,
    GatewayToolName.SUBMIT_INVESTIGATION_INTENTS: AllowedAction.SUBMIT_INVESTIGATION_INTENTS,
    GatewayToolName.REQUEST_CONCLUSION: AllowedAction.REQUEST_CONCLUSION,
    GatewayToolName.SUBMIT_EVIDENCE_REVIEW: AllowedAction.SUBMIT_EVIDENCE_REVIEW,
    GatewayToolName.SUBMIT_CONCLUSION_CANDIDATE: AllowedAction.SUBMIT_CONCLUSION_CANDIDATE,
}


GATEWAY_TOOLS_BY_PHASE: dict[SopPhase, frozenset[GatewayToolName]] = {
    SopPhase.BOOTSTRAP: frozenset(),
    SopPhase.ADAPTING: frozenset(
        {
            GatewayToolName.GET_CAPABILITY_SCHEMA,
            GatewayToolName.COMPARE_CAPABILITY_SCHEMA,
            GatewayToolName.GET_ASSET_SEMANTICS,
            GatewayToolName.SUBMIT_ADAPTATION_CANDIDATE,
        }
    ),
    SopPhase.PLANNING: frozenset(
        {
            GatewayToolName.GET_CASE_SNAPSHOT,
            GatewayToolName.READ_EVIDENCE_SUBGRAPH,
            GatewayToolName.SUBMIT_INVESTIGATION_INTENTS,
            GatewayToolName.REQUEST_CONCLUSION,
        }
    ),
    SopPhase.QUERYING: frozenset(),
    SopPhase.REVIEWING: frozenset(
        {
            GatewayToolName.READ_RAW_EVIDENCE_FRAGMENT,
            GatewayToolName.GET_ASSET_SEMANTICS,
            GatewayToolName.SUBMIT_EVIDENCE_REVIEW,
        }
    ),
    SopPhase.CONCLUDING: frozenset(
        {
            GatewayToolName.GET_CASE_SNAPSHOT,
            GatewayToolName.READ_EVIDENCE_SUBGRAPH,
            GatewayToolName.SUBMIT_CONCLUSION_CANDIDATE,
        }
    ),
    SopPhase.VERIFYING: frozenset(),
    SopPhase.TERMINAL: frozenset(),
}
