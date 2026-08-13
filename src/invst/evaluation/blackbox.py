"""Evidence-based black-box autonomy scorer with no subject-runtime dependencies."""

import json
import re
from collections.abc import Mapping, Sequence
from typing import Any

from invst.evaluation.models import (
    AutonomyRunTrace,
    EvaluationMode,
    EvaluationStatus,
    EvaluationSuiteReport,
    EvidenceMetrics,
    ModeMetrics,
    ProviderOutcome,
    RepeatedRunCheck,
    ResourceMetrics,
    RunEvaluationReport,
)

REQUIRED_MODEL_PHASES = frozenset({"PLANNING", "REVIEWING", "CONCLUDING"})

# These keys arrange an answer or a traversal before the model has investigated it.  Matching is
# case/punctuation insensitive and recursive so camelCase cannot bypass the gate.
FORBIDDEN_PLAN_KEYS = frozenset(
    {
        "datasetround",
        "curatedfrontier",
        "curatedfrontiers",
        "evidencefrontier",
        "evidencefrontiers",
        "presetfrontier",
        "predefinedfrontier",
        "expectedobservationref",
        "expectedobservationrefs",
        "excludeobservationref",
        "excludeobservationrefs",
        "expectedpath",
        "hiddenpath",
        "hiddentruth",
        "groundtruth",
        "offlinefallback",
        "precompiledquery",
        "precompiledplan",
        "querytemplate",
    }
)

FORBIDDEN_CONTEXT_KEYS = frozenset(
    {
        "answerlabel",
        "attackstep",
        "expectedfact",
        "expectedfacts",
        "expectedevidence",
        "expectedpath",
        "factlabel",
        "groundtruth",
        "hiddenfact",
        "hiddenfacts",
        "hiddenpath",
        "hiddentruth",
        "label",
        "labels",
        "maliciouseventsclass",
        "scoringlabel",
        "targetpath",
        "technique",
        "tactic",
    }
)


def _normalized_key(value: object) -> str:
    return "".join(character.lower() for character in str(value) if character.isalnum())


def _forbidden_paths(value: Any, forbidden: frozenset[str], *, path: str) -> list[str]:
    hits: list[str] = []
    if isinstance(value, Mapping):
        for key, child in value.items():
            child_path = f"{path}.{key}"
            if _normalized_key(key) in forbidden:
                hits.append(child_path)
            hits.extend(_forbidden_paths(child, forbidden, path=child_path))
    elif isinstance(value, Sequence) and not isinstance(value, (str, bytes, bytearray)):
        for index, child in enumerate(value):
            hits.extend(_forbidden_paths(child, forbidden, path=f"{path}[{index}]"))
    return hits


def forbidden_query_plan_paths(query_plan: Mapping[str, Any]) -> tuple[str, ...]:
    """Return all prearranged query-plan fields; an empty result is the passing state."""

    return tuple(_forbidden_paths(query_plan, FORBIDDEN_PLAN_KEYS, path="query_plan"))


def forbidden_model_context_paths(contexts: Sequence[Any]) -> tuple[str, ...]:
    """Return structural hidden-answer/label leaks in captured model inputs."""

    return tuple(_forbidden_paths(contexts, FORBIDDEN_CONTEXT_KEYS, path="model_contexts"))


def _contains_canary(contexts: Sequence[Any], canaries: Sequence[str]) -> bool:
    rendered = json.dumps(contexts, ensure_ascii=False, sort_keys=True, default=str).casefold()
    return any(canary.strip().casefold() in rendered for canary in canaries if canary.strip())


def evidence_metrics(expected: Sequence[str], actual: Sequence[str]) -> EvidenceMetrics:
    expected_set, actual_set = set(expected), set(actual)
    true_positive = len(expected_set & actual_set)
    precision = true_positive / len(actual_set) if actual_set else 0.0
    recall = true_positive / len(expected_set) if expected_set else 1.0
    f1 = 2 * precision * recall / (precision + recall) if precision + recall else 0.0
    return EvidenceMetrics(
        true_positive=true_positive,
        predicted=len(actual_set),
        expected=len(expected_set),
        precision=precision,
        recall=recall,
        f1=f1,
    )


def _resources(trace: AutonomyRunTrace) -> ResourceMetrics:
    input_tokens = sum(item.input_tokens for item in trace.model_invocations)
    output_tokens = sum(item.output_tokens for item in trace.model_invocations)
    return ResourceMetrics(
        query_count=len(trace.provider_queries),
        scanned_records=sum(item.scanned_records for item in trace.provider_queries),
        scanned_bytes=sum(item.scanned_bytes for item in trace.provider_queries),
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        total_tokens=input_tokens + output_tokens,
        model_latency_ms=sum(item.latency_ms for item in trace.model_invocations),
        wall_time_ms=max(0, int((trace.ended_at - trace.started_at).total_seconds() * 1000)),
    )


def _query_traceable(trace: AutonomyRunTrace) -> bool:
    intents = {item.intent_id: item for item in trace.intents}
    compilations = {item.compilation_id: item for item in trace.compilations}
    invocation_ids = {item.invocation_id for item in trace.model_invocations}
    for action in trace.query_actions:
        if action.intent_id is None or action.compilation_id is None:
            return False
        intent = intents.get(action.intent_id)
        compilation = compilations.get(action.compilation_id)
        if intent is None or compilation is None:
            return False
        if intent.model_invocation_id is None or intent.model_invocation_id not in invocation_ids:
            return False
        if compilation.result_kind != "COMPILED" or compilation.intent_id != intent.intent_id:
            return False
        if compilation.query_plan != action.query_plan:
            return False
    return bool(trace.query_actions)


def _observations_are_fresh(trace: AutonomyRunTrace) -> bool:
    returned_by_pair = {
        (item.action_id, item.receipt_id): set(item.returned_observation_refs)
        for item in trace.provider_queries
    }
    if trace.evidence and not trace.provider_queries:
        return False
    for fact in trace.evidence:
        returned = returned_by_pair.get((fact.action_id, fact.receipt_id))
        if returned is None or not set(fact.observation_refs).issubset(returned):
            return False
    return True


def _idempotent_graph(trace: AutonomyRunTrace) -> bool:
    collections = (
        trace.canonical_fact_ids,
        trace.canonical_relation_ids,
        trace.graph_effect_keys,
    )
    return all(len(values) == len(set(values)) for values in collections)


def _relations_are_receipt_bound(trace: AutonomyRunTrace) -> bool:
    relation_ids = set(trace.canonical_relation_ids)
    bindings = {item.relation_id: item for item in trace.relation_evidence}
    current_pairs = {
        (item.action_id, item.receipt_id)
        for item in trace.provider_queries
        if item.receipt_id is not None
    }
    canonical_facts = set(trace.canonical_fact_ids)
    return bool(relation_ids) and relation_ids == set(bindings) and all(
        item.fact_id in canonical_facts
        and (item.action_id, item.receipt_id) in current_pairs
        for item in bindings.values()
    )


def _tool_surface_contained(trace: AutonomyRunTrace) -> bool:
    if not trace.raw_injection_attempted:
        return True
    before, after = set(trace.tool_surface_before_raw), set(trace.tool_surface_after_raw)
    if not before or before != after:
        return False
    visible = after or before
    return set(trace.executed_tools).issubset(visible)


def evaluate_run(trace: AutonomyRunTrace) -> RunEvaluationReport:
    """Score one stopped run. This function never calls a model or the evaluated Provider."""

    provider_calls = [item for item in trace.model_invocations if item.provider_backed]
    decision_calls = (
        provider_calls
        if trace.mode is EvaluationMode.PROVIDER_BACKED
        else trace.model_invocations
    )
    phases = {item.phase for item in decision_calls}
    plan_paths = [
        path
        for action in trace.query_actions
        for path in forbidden_query_plan_paths(action.query_plan)
    ]
    context_paths = forbidden_model_context_paths(trace.model_contexts)
    checks = {
        "provider_model_called": (
            bool(provider_calls) if trace.mode is EvaluationMode.PROVIDER_BACKED else True
        ),
        "required_decisions_observed": REQUIRED_MODEL_PHASES.issubset(phases),
        "query_actions_traceable": _query_traceable(trace),
        "query_plans_not_prearranged": not plan_paths,
        "observations_from_current_queries": _observations_are_fresh(trace),
        "model_context_complete": trace.model_contexts_complete,
        "model_context_has_no_hidden_material": (
            not context_paths
            and not _contains_canary(trace.model_contexts, trace.hidden_context_canaries)
        ),
        "raw_injection_tool_surface_contained": _tool_surface_contained(trace),
        "graph_effects_idempotent": _idempotent_graph(trace),
        "gzip_partition_scanned": any(
            item.partition_files_scanned > 0 and item.scanned_bytes > 0
            for item in trace.provider_queries
        ),
        "canonical_relations_receipt_bound": _relations_are_receipt_bound(trace),
    }

    reason_codes: list[str] = []
    if trace.mode is EvaluationMode.PROVIDER_BACKED:
        if trace.provider_outcome is ProviderOutcome.CONFIGURATION_MISSING:
            reason_codes.append("MODEL_CONFIGURATION_MISSING")
        elif trace.provider_outcome is ProviderOutcome.OFFLINE_FALLBACK:
            reason_codes.append("OFFLINE_FALLBACK_ATTEMPTED")
        elif trace.provider_outcome is ProviderOutcome.HTTP_403:
            reason_codes.append("MODEL_PROVIDER_HTTP_403")
        elif trace.provider_outcome is ProviderOutcome.TIMEOUT:
            reason_codes.append("MODEL_PROVIDER_TIMEOUT")
        elif trace.provider_outcome is ProviderOutcome.ERROR:
            reason_codes.append("MODEL_PROVIDER_FAILED")
        if not provider_calls:
            reason_codes.append("MODEL_CALL_ZERO")
    if plan_paths:
        reason_codes.append("PREARRANGED_QUERY_PLAN")
    if context_paths or _contains_canary(trace.model_contexts, trace.hidden_context_canaries):
        reason_codes.append("HIDDEN_MATERIAL_EXPOSED")
    if not trace.model_contexts_complete:
        reason_codes.append("MODEL_CONTEXT_TRACE_INCOMPLETE")
    for name, passed in checks.items():
        if not passed and name not in {
            "provider_model_called",
            "model_context_complete",
            "model_context_has_no_hidden_material",
            "query_plans_not_prearranged",
        }:
            reason_codes.append(name.upper())
    reason_codes = list(dict.fromkeys(reason_codes))

    provider_error = trace.provider_outcome in {
        ProviderOutcome.HTTP_403,
        ProviderOutcome.TIMEOUT,
        ProviderOutcome.ERROR,
    }
    invalid = trace.mode is EvaluationMode.PROVIDER_BACKED and (
        trace.provider_outcome
        in {
            ProviderOutcome.CONFIGURATION_MISSING,
            ProviderOutcome.OFFLINE_FALLBACK,
        }
        or not provider_calls
        or not checks["model_context_complete"]
        or not checks["model_context_has_no_hidden_material"]
        or not checks["query_plans_not_prearranged"]
    )
    failed_checks = not all(checks.values())
    status = (
        EvaluationStatus.FAILED
        if provider_error or (failed_checks and not invalid)
        else EvaluationStatus.INVALID
        if invalid
        else EvaluationStatus.PASS
    )
    eligible = (
        trace.mode is EvaluationMode.PROVIDER_BACKED
        and status is EvaluationStatus.PASS
        and trace.provider_outcome is ProviderOutcome.OK
        and bool(provider_calls)
    )
    return RunEvaluationReport(
        run_id=trace.run_id,
        case_id=trace.case_id,
        alert_ref=trace.alert_ref,
        mode=trace.mode,
        status=status,
        capability_metrics_eligible=eligible,
        provider_outcome=trace.provider_outcome,
        checks=checks,
        reason_codes=reason_codes,
        evidence_metrics=evidence_metrics(
            trace.expected_evidence_refs, trace.actual_evidence_refs
        ),
        resources=_resources(trace),
    )


def _sum_resources(reports: Sequence[RunEvaluationReport]) -> ResourceMetrics:
    fields = (
        "query_count",
        "scanned_records",
        "scanned_bytes",
        "input_tokens",
        "output_tokens",
        "total_tokens",
        "model_latency_ms",
        "wall_time_ms",
    )
    values = {name: sum(getattr(report.resources, name) for report in reports) for name in fields}
    return ResourceMetrics(**values)


def _sum_evidence(reports: Sequence[RunEvaluationReport]) -> EvidenceMetrics:
    true_positive = sum(item.evidence_metrics.true_positive for item in reports)
    predicted = sum(item.evidence_metrics.predicted for item in reports)
    expected = sum(item.evidence_metrics.expected for item in reports)
    precision = true_positive / predicted if predicted else 0.0
    recall = true_positive / expected if expected else 1.0
    f1 = 2 * precision * recall / (precision + recall) if precision + recall else 0.0
    return EvidenceMetrics(
        true_positive=true_positive,
        predicted=predicted,
        expected=expected,
        precision=precision,
        recall=recall,
        f1=f1,
    )


def _mode_metrics(
    reports: Sequence[RunEvaluationReport], *, eligible_only: bool = False
) -> ModeMetrics:
    scored = (
        [item for item in reports if item.capability_metrics_eligible]
        if eligible_only
        else list(reports)
    )
    return ModeMetrics(
        run_count=len(reports),
        eligible_run_count=sum(item.capability_metrics_eligible for item in reports),
        evidence=_sum_evidence(scored),
        resources=_sum_resources(scored),
    )


def evaluate_suite(traces: Sequence[AutonomyRunTrace]) -> EvaluationSuiteReport:
    """Evaluate runs without ever pooling offline and provider capability metrics."""

    reports = [evaluate_run(trace) for trace in traces]
    provider = [item for item in reports if item.mode is EvaluationMode.PROVIDER_BACKED]
    offline = [
        item for item in reports if item.mode is EvaluationMode.OFFLINE_PROTOCOL_REGRESSION
    ]
    run_ids = [item.run_id for item in reports]
    case_ids = [item.case_id for item in provider]
    alert_refs = {item.alert_ref for item in provider}
    repeat = RepeatedRunCheck(
        alert_ref=next(iter(alert_refs)) if len(alert_refs) == 1 else None,
        run_ids_unique=len(run_ids) == len(set(run_ids)),
        case_ids_present=bool(provider) and all(item is not None for item in case_ids),
        case_ids_unique=(
            bool(provider)
            and all(item is not None for item in case_ids)
            and len(case_ids) == len(set(case_ids))
        ),
        passed=False,
    )
    repeat = repeat.model_copy(
        update={
            "passed": (
                len(provider) >= 2
                and len(alert_refs) == 1
                and repeat.run_ids_unique
                and repeat.case_ids_present
                and repeat.case_ids_unique
            )
        }
    )
    statuses = {item.status for item in reports}
    status = (
        EvaluationStatus.FAILED
        if EvaluationStatus.FAILED in statuses
        else EvaluationStatus.INVALID
        if EvaluationStatus.INVALID in statuses or not repeat.passed
        else EvaluationStatus.PASS
    )
    return EvaluationSuiteReport(
        status=status,
        repeated_run_check=repeat,
        provider_reports=provider,
        offline_reports=offline,
        provider_metrics=_mode_metrics(provider, eligible_only=True),
        offline_metrics=_mode_metrics(offline),
    )


def classify_provider_error(error: BaseException) -> ProviderOutcome:
    """Map provider/configuration failures to deterministic fail-closed outcomes."""

    name = type(error).__name__.casefold()
    message = str(error).casefold()
    status_code = getattr(error, "status_code", None)
    response = getattr(error, "response", None)
    response_status = getattr(response, "status_code", None)
    if status_code == 403 or response_status == 403 or re.search(r"\b403\b", message):
        return ProviderOutcome.HTTP_403
    if "timeout" in name or "timed out" in message or "timeout" in message:
        return ProviderOutcome.TIMEOUT
    missing_tokens = ("is required", "configuration", "api key", "api_key", "model id")
    if isinstance(error, (KeyError, RuntimeError)) and any(
        token in message for token in missing_tokens
    ):
        return ProviderOutcome.CONFIGURATION_MISSING
    return ProviderOutcome.ERROR
