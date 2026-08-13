"""The release scorer proves observable autonomy properties, not model prose quality."""

from uuid import uuid4

from invst.evaluation import (
    EvaluationMode,
    EvaluationStatus,
    ProviderOutcome,
    evaluate_run,
    evaluate_suite,
    forbidden_query_plan_paths,
)
from tests.autonomous_e2e.factories import passing_trace


def test_same_alert_runs_have_distinct_run_and_case_ids() -> None:
    first, second = passing_trace(), passing_trace()

    report = evaluate_suite([first, second])

    assert report.status is EvaluationStatus.PASS
    assert report.repeated_run_check.passed
    assert report.repeated_run_check.run_ids_unique
    assert report.repeated_run_check.case_ids_unique


def test_provider_run_proves_calls_decisions_and_intent_compilation_lineage() -> None:
    report = evaluate_run(passing_trace())

    assert report.status is EvaluationStatus.PASS
    assert report.capability_metrics_eligible
    assert report.checks["provider_model_called"]
    assert report.checks["required_decisions_observed"]
    assert report.checks["query_actions_traceable"]


def test_query_plan_rejects_dataset_round_and_prearranged_frontier_recursively() -> None:
    assert forbidden_query_plan_paths(
        {
            "arguments": {
                "datasetRound": 2,
                "nested": {"curated_frontier": ["known-answer-step"]},
            }
        }
    ) == (
        "query_plan.arguments.datasetRound",
        "query_plan.arguments.nested.curated_frontier",
    )


def test_observation_must_come_from_this_runs_action_and_receipt() -> None:
    trace = passing_trace()
    forged = trace.model_copy(
        update={
            "evidence": [
                trace.evidence[0].model_copy(
                    update={"observation_refs": ["prearranged-observation"]}
                )
            ]
        }
    )

    report = evaluate_run(forged)

    assert report.status is EvaluationStatus.FAILED
    assert not report.checks["observations_from_current_queries"]


def test_metrics_include_quality_queries_scan_tokens_and_time() -> None:
    report = evaluate_run(passing_trace())

    assert report.evidence_metrics.precision == 0.5
    assert report.evidence_metrics.recall == 0.5
    assert report.evidence_metrics.f1 == 0.5
    assert report.resources.query_count == 1
    assert report.resources.scanned_records == 50
    assert report.resources.scanned_bytes == 4096
    assert report.resources.input_tokens == 30
    assert report.resources.output_tokens == 15
    assert report.resources.total_tokens == 45
    assert report.resources.model_latency_ms == 300
    assert report.resources.wall_time_ms == 2000


def test_offline_and_provider_metrics_are_never_pooled() -> None:
    provider_runs = [passing_trace(), passing_trace()]
    offline = passing_trace(mode=EvaluationMode.OFFLINE_PROTOCOL_REGRESSION)

    report = evaluate_suite([*provider_runs, offline])
    payload = report.as_jsonable()

    assert report.provider_metrics.run_count == 2
    assert report.provider_metrics.eligible_run_count == 2
    assert report.provider_metrics.resources.query_count == 2
    assert report.offline_metrics.run_count == 1
    assert report.offline_metrics.eligible_run_count == 0
    assert report.offline_metrics.resources.query_count == 1
    assert "combined_metrics" not in payload


def test_duplicate_run_or_case_identity_invalidates_the_suite() -> None:
    run_id, case_id = uuid4(), uuid4()
    first = passing_trace(run_id=run_id, case_id=case_id)
    second = passing_trace(run_id=run_id, case_id=case_id)

    report = evaluate_suite([first, second])

    assert report.status is EvaluationStatus.INVALID
    assert not report.repeated_run_check.passed


def test_offline_fallback_is_never_provider_capability_evidence() -> None:
    trace = passing_trace().model_copy(
        update={"provider_outcome": ProviderOutcome.OFFLINE_FALLBACK}
    )

    report = evaluate_run(trace)

    assert report.status is EvaluationStatus.INVALID
    assert not report.capability_metrics_eligible
    assert "OFFLINE_FALLBACK_ATTEMPTED" in report.reason_codes


def test_invalid_provider_run_is_excluded_from_aggregate_capability_metrics() -> None:
    valid = [passing_trace(), passing_trace()]
    invalid = passing_trace().model_copy(update={"model_invocations": []})

    report = evaluate_suite([*valid, invalid])

    assert report.provider_metrics.run_count == 3
    assert report.provider_metrics.eligible_run_count == 2
    assert report.provider_metrics.resources.query_count == 2
