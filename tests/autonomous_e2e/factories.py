"""Sanitized black-box traces shared by autonomy tests."""

from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

from pydantic import JsonValue

from invst.evaluation import (
    AutonomyRunTrace,
    CompilationTrace,
    EvaluationMode,
    EvidenceTrace,
    IntentTrace,
    ModelInvocationTrace,
    ProviderOutcome,
    ProviderQueryTrace,
    QueryActionTrace,
    RelationEvidenceTrace,
    WorkerAttemptTrace,
)

ALERT_REF = "provider-alert:same-alert"


def safe_plan() -> dict[str, JsonValue]:
    return {
        "contract_version": "frozen-provider-query-plan.v1",
        "arguments": {"host": "host-a", "event_type": "network_connection"},
        "collection_scope": {
            "start": "2026-08-13T00:00:00Z",
            "end": "2026-08-13T01:00:00Z",
            "max_results": 20,
        },
    }


def passing_trace(
    *,
    run_id: UUID | None = None,
    case_id: UUID | None = None,
    mode: EvaluationMode = EvaluationMode.PROVIDER_BACKED,
) -> AutonomyRunTrace:
    run_id, case_id = run_id or uuid4(), case_id or uuid4()
    provider_backed = mode is EvaluationMode.PROVIDER_BACKED
    invocation_ids = [f"invocation-{run_id}-{phase}" for phase in range(3)]
    intent_id = f"intent-{run_id}"
    compilation_id = f"compile-{run_id}"
    action_id = f"action-{run_id}"
    receipt_id = f"receipt-{run_id}"
    observation_ref = f"provider-observation-{run_id}"
    plan = safe_plan()
    started = datetime(2026, 8, 13, tzinfo=UTC)
    return AutonomyRunTrace(
        run_id=run_id,
        case_id=case_id,
        alert_ref=ALERT_REF,
        mode=mode,
        provider_outcome=ProviderOutcome.OK,
        started_at=started,
        ended_at=started + timedelta(seconds=2),
        model_invocations=[
            ModelInvocationTrace(
                invocation_id=invocation_id,
                phase=phase,
                provider_backed=provider_backed,
                input_tokens=10,
                output_tokens=5,
                latency_ms=100,
            )
            for invocation_id, phase in zip(
                invocation_ids,
                ("PLANNING", "REVIEWING", "CONCLUDING"),
                strict=True,
            )
        ],
        model_contexts=[
            {"alert": {"ref": ALERT_REF}, "instruction": "investigate from public evidence"}
        ],
        model_contexts_complete=True,
        hidden_context_canaries=["HIDDEN-CANARY-DO-NOT-EXPOSE"],
        intents=[
            IntentTrace(
                intent_id=intent_id,
                model_invocation_id=invocation_ids[0],
                payload={"relation_or_activity": "network connection"},
            )
        ],
        compilations=[
            CompilationTrace(
                compilation_id=compilation_id,
                intent_id=intent_id,
                result_kind="COMPILED",
                query_plan=plan,
            )
        ],
        query_actions=[
            QueryActionTrace(
                action_id=action_id,
                intent_id=intent_id,
                compilation_id=compilation_id,
                query_plan=plan,
            )
        ],
        provider_queries=[
            ProviderQueryTrace(
                query_id=f"query-{run_id}",
                action_id=action_id,
                receipt_id=receipt_id,
                returned_observation_refs=[observation_ref],
                scanned_records=50,
                scanned_bytes=4096,
                partition_files_scanned=1,
            )
        ],
        evidence=[
            EvidenceTrace(
                fact_id=f"fact-{run_id}",
                action_id=action_id,
                receipt_id=receipt_id,
                observation_refs=[observation_ref],
            )
        ],
        relation_evidence=[
            RelationEvidenceTrace(
                relation_id=f"relation-{run_id}",
                fact_id=f"fact-{run_id}",
                action_id=action_id,
                receipt_id=receipt_id,
            )
        ],
        worker_attempts=[
            WorkerAttemptTrace(attempt_id=f"attempt-{run_id}", action_id=action_id)
        ],
        canonical_fact_ids=[f"fact-{run_id}"],
        canonical_relation_ids=[f"relation-{run_id}"],
        graph_effect_keys=[f"graph-effect-{run_id}"],
        expected_evidence_refs=[observation_ref, f"missed-{run_id}"],
        actual_evidence_refs=[observation_ref, f"extra-{run_id}"],
    )
