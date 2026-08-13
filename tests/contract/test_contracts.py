"""Closed-world contract, round-trip and invariant tests."""

from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

import pytest
from pydantic import BaseModel, ValidationError

from invst.contracts.autonomy import (
    CaseEvent,
    EvaluationRun,
    EvaluationValidity,
    FrozenProviderQueryPlan,
    IntentCompilationResult,
    InvestigationIntent,
    ProviderAlertDescriptor,
    ProviderBaselineVersion,
)
from invst.contracts.compiler import (
    CompiledQueryPlan,
    IntentCompilerRequest,
    IntentRefinementFeedback,
)
from invst.contracts.export import SCHEMA_MODELS
from invst.contracts.governance import (
    CandidateWorkingCopyRef,
    HumanWaitInterrupt,
    ReviewSessionRef,
    SubmitReviewDecisionsRequest,
    SubmitReviewDecisionsResult,
)
from invst.contracts.persistence import (
    AgentActivation,
    AgentDispatch,
    CaseState,
    InvestigationTreeDocument,
    QueryActionStateSnapshot,
    QueryAttemptStateSnapshot,
    RoundStateSnapshot,
    SopDecision,
    WakeupEvent,
)
from invst.contracts.projection import CanonicalGraphSnapshot, EvidenceSubgraphResult
from invst.contracts.raw import RawFragmentHandle, RawFragmentRequest, RawReadPrincipal
from invst.contracts.settings import Environment, ProductionBounds, ProviderConfig, Settings
from invst.contracts.skills import (
    ActivationFinal,
    CapabilityAdaptationOutput,
    CaseConclusionOutput,
    EvidenceReviewOutput,
    FrontierPlanningOutput,
    PhaseInvocationContext,
    RuntimeTaskEnvelope,
)
from invst.contracts.tools import (
    AlertTracingReport,
    GatewayResponse,
    RequestMetadata,
    StartAlertTracingRequest,
    StartAlertTracingResult,
    TaskListResult,
    TaskStatus,
)

U1 = UUID("00000000-0000-7000-8000-000000000001")
U2 = UUID("00000000-0000-7000-8000-000000000002")
NOW = datetime(2026, 8, 11, 12, 0, tzinfo=UTC)
SHA = "a" * 64


def phase_context() -> dict[str, Any]:
    return {
        "invocation_id": U1,
        "task_id": U1,
        "subagent_thread_id": U1,
        "activation_id": U1,
        "canonical_phase": "PLANNING",
        "state_version": 17,
        "phase_contract": "frontier-planning.v1",
        "autonomy_policy_version": "policy-v1",
        "case_id": U1,
        "round_id": U2,
        "commit_id": U1,
        "tree_version": 7,
        "graph_version": 7,
        "asset_context": {
            "mode": "APPROVED",
            "adapter_version_ref": "adapter-v1",
            "strategy_version_ref": "strategy-v1",
        },
        "access_scope": {
            "deployment_id": U1,
            "data_source_instance_ids": [U1],
            "allowed_receipt_ids": [],
            "allowed_time_range": {
                "start": NOW - timedelta(hours=1),
                "end": NOW,
            },
        },
        "budget": {
            "input_tokens_remaining": 1000,
            "output_tokens_max": 500,
            "context_tool_calls_remaining": 4,
            "raw_records_remaining": 0,
        },
        "allowed_actions": ["REQUEST_CONCLUSION"],
        "activation_budget": {
            "model_steps_remaining": 8,
            "tool_calls_remaining": 10,
            "wall_time_ms_remaining": 80_000,
        },
        "task": {"gap_ref": str(U2)},
        "prior_failures": [],
        "output_schema": "activation-final.v1",
    }


SAMPLES: dict[type[BaseModel], dict[str, Any]] = {
    ActivationFinal: {
        "activation_id": U1,
        "observed_state_version": 17,
        "disposition": "YIELDED",
        "reason_code": "WAITING_EXTERNAL",
        "working_summary": {
            "objective": "Trace the alert entry path",
            "selected_frontier_refs": [U2],
            "pending_semantic_action": None,
            "canonical_refs": ["commit:7"],
        },
    },
    AgentActivation: {
        "activation_id": U1,
        "dispatch_id": U1,
        "case_id": U1,
        "subagent_thread_id": U1,
        "input_state_version": 0,
        "input_phase": "BOOTSTRAP",
        "state": "CREATED",
        "budget": {"model_steps": 12},
    },
    AgentDispatch: {
        "dispatch_id": U1,
        "deployment_id": U1,
        "case_id": U1,
        "task_id": U1,
        "main_thread_id": "main-thread",
        "subagent_thread_id": U2,
        "subagent_graph_id": "alert-tracing-v1",
        "start_effect_key": "start:alert:1",
        "runtime_status": "QUEUED",
        "created_at": NOW,
    },
    AlertTracingReport: {
        "task_id": U1,
        "case_id": U1,
        "result": "SUCCEEDED",
        "main_path": {
            "entities": [{"entity_id": U1, "entity_type": "HOST", "display_value": "host-a"}],
            "relations": [],
        },
        "other_valid_paths": [],
        "fact_refs": [],
        "receipt_refs": [],
        "excluded_branch_refs": [],
        "missing_evidence": [],
        "strategy_version_ref": "strategy-v1",
        "asset_bundle_version_id": U2,
        "external_action_status": "ESCALATED",
        "generated_at": NOW,
    },
    TaskStatus: {
        "task_id": U1,
        "case_id": U1,
        "runtime_status": "QUEUED",
        "lifecycle_status": "CREATED",
        "phase": "BOOTSTRAP",
        "investigation_result": None,
        "external_action_status": "NOT_REQUIRED",
        "state_version": 0,
        "waiting_reason": None,
        "progress_summary": "phase=BOOTSTRAP; commit=0",
        "report_available": False,
    },
    TaskListResult: {
        "items": [],
        "next_cursor": None,
    },
    CapabilityAdaptationOutput: {
        "capability_snapshot_ref": U1,
        "capability_interpretations": [],
        "field_semantics": [],
        "query_recipes": [],
        "strategy_draft": {
            "entry_path_requirements": [],
            "identity_constraints": [],
            "time_constraints": [],
            "allowed_observed_relation_types": [],
        },
        "unresolved_items": [],
        "recommended_action": "NEEDS_METADATA",
    },
    CandidateWorkingCopyRef: {
        "candidate_id": U1,
        "deployment_id": U2,
        "data_source_instance_id": U1,
        "capability_snapshot_id": U2,
        "content_digest": SHA,
        "status": "ACTIVE",
        "adapter": {},
        "strategy": {},
        "combination": {},
    },
    CaseEvent: {
        "event_id": U1,
        "evaluation_run_id": U2,
        "case_id": U1,
        "sequence": 1,
        "kind": "CASE_CREATED",
        "occurred_at": NOW,
        "state_version": 0,
        "commit_id": U2,
        "phase": "BOOTSTRAP",
        "lifecycle_status": "CREATED",
        "subject_ref": "case:1",
        "related_refs": ["alert:1"],
        "status_code": "CREATED",
        "event_digest": SHA,
    },
    CaseConclusionOutput: {
        "recommended_terminal": "INCONCLUSIVE",
        "strategy_version_ref": "strategy-v1",
        "entry_path_candidates": [],
        "recommended_primary_path_ref": None,
        "excluded_branches": [],
        "remaining_gaps": [],
        "block_reason": {"scope": None, "code": None, "refs": []},
        "human_readable_summary": "Evidence remains insufficient.",
    },
    CaseState: {
        "case_id": U1,
        "deployment_id": U1,
        "asset_mode": "APPROVED",
        "lifecycle_status": "RUNNING",
        "sop_phase": "PLANNING",
        "investigation_result": None,
        "state_version": 17,
        "external_action_status": "NOT_REQUIRED",
        "current_commit_id": U1,
        "current_commit_seq": 7,
    },
    InvestigationTreeDocument: {
        "objective": "Trace the alert entry path",
        "initial_entity_refs": ["alert:host-a"],
        "external_claim_refs": ["alert:1"],
        "root_branch_ref": U1,
        "branches": [
            {
                "branch_ref": U1,
                "label": "Primary alert branch",
                "status": "ACTIVE",
                "parent_branch_ref": None,
                "gap_refs": [U2],
                "hypothesis_refs": [],
                "evidence_refs": [],
                "reason": "Initial branch created from the alert.",
            }
        ],
        "gaps": [
            {
                "gap_ref": U2,
                "description": "Identify the next directly observed relation.",
                "status": "OPEN",
                "source_refs": ["alert:1"],
            }
        ],
        "hypotheses": [],
        "active_frontier_refs": [U2],
        "pruned_branch_refs": [],
        "completed_rounds": [],
        "conclusion_ready": False,
    },
    CanonicalGraphSnapshot: {
        "case_id": U1,
        "commit_id": U2,
        "commit_seq": 1,
        "entities": [],
        "facts": [],
        "relations": [],
        "graph_digest": SHA,
    },
    CompiledQueryPlan: {
        "kind": "COMPILED",
        "query_plan": {
            "plan_id": U1,
            "intent_ref": U2,
            "asset_ref": {"mode": "APPROVED", "version_or_digest": "asset-v1"},
            "capability_ref": "security.read-events",
            "schema_fingerprint": SHA,
            "read_only_proof": {
                "declaration_ref": "capability:security.read-events:readonly",
                "verdict": "VERIFIED",
            },
            "arguments": {"entities": ["HOST:host-a"], "max_results": 10},
            "collection_scope": {
                "entities": ["HOST:host-a"],
                "start": NOW.isoformat(),
                "end": (NOW + timedelta(minutes=5)).isoformat(),
                "fields": ["network_event"],
                "max_results": 10,
            },
            "expected_result_contract": {
                "record_paths": ["$[*]"],
                "schema_ref": "schema:security-event-v1",
            },
            "estimated_usage": {"calls": 1, "rows": 10, "bytes": 10240, "cost_units": 1},
            "plan_digest": SHA,
        },
    },
    EvidenceReviewOutput: {
        "receipt_refs": [U1],
        "observation_candidates": [],
        "external_claim_candidates": [],
        "semantic_inferences": [],
        "coverage": {"reviewed_record_selectors": [], "skipped": []},
    },
    EvidenceSubgraphResult: {
        "case_id": U1,
        "commit_id": U2,
        "commit_seq": 1,
        "entities": [],
        "facts": [],
        "relations": [],
        "graph_digest": SHA,
        "source": "postgres_canonical",
    },
    EvaluationRun: {
        "evaluation_run_id": U1,
        "task_id": U2,
        "case_id": U1,
        "provider_baseline_ref": "provider:dedale:v1",
        "alert_ref": "alert:dedale:1",
        "alert_descriptor_digest": SHA,
        "mode": "PROVIDER_BACKED",
        "model_provider": "openai-compatible",
        "model_id": "model-v1",
        "model_revision": None,
        "prompt_bundle_ref": "prompt:alert-tracing:v1",
        "autonomy_policy_version_ref": "autonomy:v1",
        "asset_ref": {"mode": "APPROVED", "version_or_digest": "asset-v1"},
        "capability_snapshot_ref": U2,
        "budget_config_digest": SHA,
        "sampling_config_digest": "b" * 64,
        "configuration_digest": "c" * 64,
        "state": "RUNNING",
        "created_at": NOW,
        "started_at": NOW,
        "ended_at": None,
        "validity": {
            "status": "PENDING",
            "provider_backed": True,
            "valid_model_invocation_count": 0,
            "offline_fallback_used": False,
            "hidden_truth_exposed": False,
            "configuration_digest_matches": True,
            "eligible_for_capability_metrics": False,
            "reason_codes": [],
        },
    },
    EvaluationValidity: {
        "status": "VALID",
        "provider_backed": True,
        "valid_model_invocation_count": 3,
        "offline_fallback_used": False,
        "hidden_truth_exposed": False,
        "configuration_digest_matches": True,
        "eligible_for_capability_metrics": True,
        "reason_codes": [],
    },
    FrozenProviderQueryPlan: {
        "plan_id": U1,
        "intent_ref": U2,
        "intent_digest": SHA,
        "provider_baseline_ref": "provider:dedale:v1",
        "alert_ref": "alert:dedale:1",
        "alert_descriptor_digest": "b" * 64,
        "authorized_scope_digest": "c" * 64,
        "asset_ref": {"mode": "APPROVED", "version_or_digest": "asset-v1"},
        "capability_ref": "dedale.search",
        "schema_fingerprint": SHA,
        "read_only_proof": {
            "declaration_ref": "capability:dedale.search:readonly",
            "verdict": "VERIFIED",
        },
        "arguments": {"hosts": ["host-a"], "text_terms": ["service creation"]},
        "collection_scope": {
            "entities": ["HOST:host-a"],
            "start": NOW.isoformat(),
            "end": (NOW + timedelta(minutes=5)).isoformat(),
            "fields": ["event_type", "process"],
            "max_results": 10,
        },
        "expected_result_contract": {
            "record_paths": ["$[*]"],
            "schema_ref": "schema:dedale-event-v1",
        },
        "estimated_usage": {"calls": 1, "rows": 10, "bytes": 10240, "cost_units": 1},
        "compiler_version": "provider-compiler-v1",
        "plan_digest": SHA,
    },
    FrontierPlanningOutput: {
        "decision": "REQUEST_CONCLUSION",
        "branch_assessments": [],
        "intents": [],
        "conclusion_request": {
            "reason": "No useful frontier remains",
            "candidate_statuses": ["INCONCLUSIVE"],
            "focus_gap_refs": [U2],
        },
    },
    GatewayResponse: {
        "result": {},
        "canonical": {
            "case_id": U1,
            "state_version": 18,
            "phase": "QUERYING",
            "commit_id": U2,
            "allowed_actions": [],
        },
        "activation_directive": "YIELD",
        "yield_reason": "WAITING_EXTERNAL",
        "effect_refs": ["action:1"],
        "error": None,
    },
    HumanWaitInterrupt: {
        "case_id": U1,
        "review_session_id": U2,
        "state_version": 18,
    },
    IntentCompilerRequest: {
        "case_id": U1,
        "round_id": U2,
        "intent_ref": U2,
        "intent": {
            "client_ref": "intent:1",
            "gap_ref": U1,
            "target_entities": [
                {
                    "entity_type": "HOST",
                    "canonical_value": "host-a",
                    "source_ref": "alert:host",
                }
            ],
            "relation_or_activity": "network_connection",
            "time_semantics": {"start": NOW, "end": NOW + timedelta(minutes=5)},
            "expected_evidence_types": ["network_event"],
            "reason": "Close the source-to-target path gap",
            "priority": 1,
            "narrowing_parent_intent_ref": None,
            "narrowing_claim": {"narrowed_dimensions": [], "unchanged_dimensions": []},
        },
        "parent_intent_and_feedback": {},
        "asset_ref": {"mode": "APPROVED", "version_or_digest": "asset-v1"},
        "capability_snapshot_ref": U1,
        "connection_constraint_ref": "connection:readonly",
        "budget_view_ref": "budget:case:1",
    },
    IntentCompilationResult: {
        "kind": "COMPILED",
        "intent_ref": U2,
        "compiler_version": "provider-compiler-v1",
        "input_digest": SHA,
        "result_digest": "b" * 64,
        "frozen_query_plan": {
            "plan_id": U1,
            "intent_ref": U2,
            "intent_digest": SHA,
            "provider_baseline_ref": "provider:dedale:v1",
            "alert_ref": "alert:dedale:1",
            "alert_descriptor_digest": "b" * 64,
            "authorized_scope_digest": "c" * 64,
            "asset_ref": {"mode": "APPROVED", "version_or_digest": "asset-v1"},
            "capability_ref": "dedale.search",
            "schema_fingerprint": SHA,
            "read_only_proof": {
                "declaration_ref": "capability:dedale.search:readonly",
                "verdict": "VERIFIED",
            },
            "arguments": {"hosts": ["host-a"]},
            "collection_scope": {
                "entities": ["HOST:host-a"],
                "start": NOW.isoformat(),
                "end": (NOW + timedelta(minutes=5)).isoformat(),
                "fields": ["event_type"],
                "max_results": 10,
            },
            "expected_result_contract": {
                "record_paths": ["$[*]"],
                "schema_ref": "schema:dedale-event-v1",
            },
            "estimated_usage": {
                "calls": 1,
                "rows": 10,
                "bytes": 10240,
                "cost_units": 1,
            },
            "compiler_version": "provider-compiler-v1",
            "plan_digest": SHA,
        },
        "refinement_feedback": None,
    },
    IntentRefinementFeedback: {
        "kind": "REFINE",
        "feedback": {
            "feedback_id": U1,
            "intent_ref": U2,
            "code": "BUDGET_ROWS",
            "violations": [
                {
                    "dimension": "RESULT_SCALE",
                    "requested": {"amount": 10},
                    "allowed": {"amount": 5},
                }
            ],
            "required_narrowing": ["RESULT_SCALE"],
            "must_not_widen": ["TIME", "ENTITIES", "FIELDS", "RESULT_SCALE"],
            "parent_comparison_digest": SHA,
            "attempt_index": 1,
        },
    },
    InvestigationIntent: {
        "client_ref": "intent:1",
        "gap_ref": U1,
        "target_entities": [
            {
                "entity_type": "HOST",
                "canonical_value": "host-a",
                "source_ref": "alert:host",
            }
        ],
        "relation_or_activity": "network_connection",
        "time_semantics": {"start": NOW, "end": NOW + timedelta(minutes=5)},
        "expected_evidence_types": ["network_event"],
        "reason": "Close the source-to-target path gap",
        "priority": 1,
        "narrowing_parent_intent_ref": None,
        "narrowing_claim": {"narrowed_dimensions": [], "unchanged_dimensions": []},
    },
    PhaseInvocationContext: phase_context(),
    ProviderAlertDescriptor: {
        "provider_baseline_ref": "provider:dedale:v1",
        "alert_ref": "alert:dedale:1",
        "alert_version": "1",
        "descriptor_digest": SHA,
        "source_instance_ref": U1,
        "status": "NEW",
        "severity": "HIGH",
        "external_claim": {
            "claim_ref": "claim:dedale:1",
            "claim_type": "SECURITY_ALERT",
            "title": "Suspicious service activity",
            "summary": "The Provider reports activity requiring investigation.",
            "occurred_at": NOW,
            "attributes": {"source": "dedale"},
        },
        "allowed_time_range": {"start": NOW - timedelta(hours=1), "end": NOW},
        "initial_entities": [
            {
                "entity_type": "HOST",
                "canonical_value": "host-a",
                "source_ref": "claim:dedale:1",
            }
        ],
        "allowed_data_source_refs": [U2],
        "allowed_capability_refs": ["dedale.search"],
        "allowed_fields": ["timestamp", "host", "event_type"],
        "known_coverage_limits": ["The baseline contains a bounded time interval."],
    },
    ProviderBaselineVersion: {
        "provider_baseline_ref": "provider:dedale:v1",
        "provider_id": "dedale-local",
        "dataset_id": "dedale-apt-2.5g",
        "dataset_version": "dataset-v1",
        "catalog_version": "catalog-v1",
        "query_contract_version": "query-v1",
        "catalog_digest": SHA,
        "capability_snapshot_ref": U1,
        "query_capability_refs": ["dedale.search"],
        "scope_semantics_version": "scope-v1",
        "provenance_refs": ["dataset:manifest:v1"],
        "read_only": True,
        "status": "DEPLOYED",
        "content_digest": "b" * 64,
    },
    QueryActionStateSnapshot: {
        "action_id": U1,
        "case_id": U1,
        "round_id": U2,
        "state": "READY",
        "attempt_count": 0,
        "max_attempts": 3,
    },
    QueryAttemptStateSnapshot: {
        "attempt_id": U1,
        "action_id": U2,
        "attempt_no": 1,
        "state": "CREATED",
        "actual_calls": 0,
        "actual_rows": 0,
        "actual_bytes": 0,
        "actual_cost_units": 0,
    },
    RawFragmentHandle: {
        "fragment_handle": "raw-handle-1",
        "receipt_id": U1,
        "content_sha256": SHA,
        "field_digests": {"record:0:$.host": "b" * 64},
        "record_count": 1,
        "truncated": False,
    },
    RawFragmentRequest: {
        "case_id": U1,
        "receipt_id": U2,
        "record_selectors": ["record:0"],
        "field_paths": ["$.host"],
        "purpose": "NORMALIZE_EVENT",
    },
    RawReadPrincipal: {
        "actor_id": "raw-reader-1",
        "deployment_id": U1,
        "roles": ["RAW_EVIDENCE_READER"],
    },
    RequestMetadata: {
        "request_id": U1,
        "trace_id": "trace-1",
        "actor": {"type": "GATEWAY", "id": "gateway-1"},
        "expected_state_version": 17,
        "deadline": NOW,
    },
    ReviewSessionRef: {
        "review_session_id": U1,
        "case_id": U2,
        "proof_id": U1,
        "candidate_id": U2,
        "candidate_digest": SHA,
        "review_digest": "b" * 64,
        "state_version": 18,
    },
    RoundStateSnapshot: {
        "round_id": U1,
        "case_id": U2,
        "round_no": 1,
        "input_commit_id": U1,
        "state": "PLANNING",
    },
    RuntimeTaskEnvelope: {
        "control": phase_context(),
        "untrusted_data_blocks": [],
    },
    Settings: {},
    SopDecision: {
        "sop_decision_id": U1,
        "case_id": U1,
        "activation_id": U1,
        "tool_call_id": "call-1",
        "input_state_version": 17,
        "input_phase": "PLANNING",
        "semantic_action": "REQUEST_CONCLUSION",
        "payload_ref": "payload:1",
        "payload_digest": SHA,
        "rationale": "Current evidence should be evaluated.",
        "result": "ACCEPTED",
        "output_state_version": 18,
        "effect_key": "conclusion:case:1:17",
        "effect_refs": ["case:1"],
        "created_at": NOW,
    },
    StartAlertTracingRequest: {
        "alert_external_ref": "alert-1",
        "alert_source_instance_id": U1,
        "allowed_time_start": NOW - timedelta(hours=1),
        "allowed_time_end": NOW,
        "initial_entities": [
            {
                "entity_type": "HOST",
                "canonical_value": "host-a",
                "source_ref": "alert:host",
            }
        ],
        "user_reason": "Trace the alert",
    },
    StartAlertTracingResult: {
        "task_id": U1,
        "case_id": U2,
        "status": "QUEUED",
    },
    SubmitReviewDecisionsRequest: {
        "review_session_id": U1,
        "review_digest": SHA,
        "current_candidate_digest": "b" * 64,
        "actor": {
            "actor_id": "reviewer-1",
            "deployment_id": U2,
            "roles": ["CASE_REVIEWER"],
        },
        "case_escalation": {
            "decision": "APPROVE",
            "reason": "Evidence supports escalation",
            "effect_key": "case-decision:1",
        },
    },
    SubmitReviewDecisionsResult: {
        "review_session_id": U1,
        "case_decision_id": U2,
        "asset_decision_id": None,
        "approved_asset_version_id": None,
        "wakeup_event_id": U1,
        "subagent_thread_id": U2,
    },
    WakeupEvent: {
        "event_id": U1,
        "case_id": U1,
        "dispatch_id": U1,
        "kind": "CASE_STARTED",
        "source_ref": "alert:1",
        "source_state_version": 0,
        "dedupe_key": "case:1:CASE_STARTED:0",
        "state": "PENDING",
        "attempts": 0,
        "max_attempts": 5,
        "created_at": NOW,
    },
}


@pytest.mark.parametrize("model", SCHEMA_MODELS.values(), ids=SCHEMA_MODELS.keys())
def test_all_snapshot_contracts_round_trip(model: type[BaseModel]) -> None:
    instance = model.model_validate(SAMPLES[model])
    restored = model.model_validate_json(instance.model_dump_json(round_trip=True))
    assert restored == instance


def test_contracts_reject_unknown_fields() -> None:
    payload = {**SAMPLES[RequestMetadata], "case_id_override": str(U2)}
    with pytest.raises(ValidationError, match="Extra inputs are not permitted"):
        RequestMetadata.model_validate(payload)


def test_sealed_state_enum_rejects_unknown_state() -> None:
    payload = {**SAMPLES[QueryActionStateSnapshot], "state": "RETRYING"}
    with pytest.raises(ValidationError):
        QueryActionStateSnapshot.model_validate(payload)


def test_production_requires_all_finite_bounds_and_provider_references() -> None:
    with pytest.raises(ValidationError, match="production settings require explicit values"):
        Settings(environment=Environment.PRODUCTION)

    settings = Settings(
        environment=Environment.PRODUCTION,
        production_bounds=ProductionBounds(
            token_limit=10_000,
            row_limit=1_000,
            byte_limit=1_000_000,
            cost_unit_limit=100,
            wall_time_ms_limit=60_000,
            raw_retention_days=30,
        ),
        providers=ProviderConfig(
            model_id="provider/model",
            object_provider="s3",
            kms_provider="external-kms",
            alert_escalation_adapter="dry-run",
        ),
    )
    assert settings.production_bounds.token_limit == 10_000


def test_planning_output_enforces_mutually_exclusive_payloads() -> None:
    payload = {
        **SAMPLES[FrontierPlanningOutput],
        "decision": "PROPOSE_INTENTS",
        "conclusion_request": SAMPLES[FrontierPlanningOutput]["conclusion_request"],
    }
    with pytest.raises(ValidationError, match="PROPOSE_INTENTS"):
        FrontierPlanningOutput.model_validate(payload)


@pytest.mark.parametrize(
    "forbidden_arguments",
    [
        {"dataset_round": 1},
        {"nested": {"evidenceRounds": []}},
        {"expected_observation_refs": ["fact:answer"]},
        {"exclude": {"observation_ref": "fact:answer"}},
        {"hidden_path": ["entry", "target"]},
        {"query_template": {"hosts": ["host-a"]}},
        {"offline_fallback": "fixed-answer"},
    ],
)
def test_frozen_provider_plan_rejects_prearranged_investigation_hints(
    forbidden_arguments: dict[str, object],
) -> None:
    payload = {**SAMPLES[FrozenProviderQueryPlan], "arguments": forbidden_arguments}
    with pytest.raises(ValidationError, match="forbidden hint key"):
        FrozenProviderQueryPlan.model_validate(payload)


def test_provider_alert_claim_rejects_hidden_truth_metadata() -> None:
    external_claim = {
        **SAMPLES[ProviderAlertDescriptor]["external_claim"],
        "attributes": {"groundTruth": {"entry": "host-a"}},
    }
    payload = {**SAMPLES[ProviderAlertDescriptor], "external_claim": external_claim}
    with pytest.raises(ValidationError, match="forbidden hint key"):
        ProviderAlertDescriptor.model_validate(payload)


@pytest.mark.parametrize(
    ("model", "field", "value"),
    [
        (ProviderBaselineVersion, "provenance_refs", ["scoring:hidden-truth:v1"]),
        (ProviderBaselineVersion, "query_capability_refs", ["provider.dataset-round"]),
        (ProviderAlertDescriptor, "allowed_fields", ["timestamp", "groundTruth"]),
        (ProviderAlertDescriptor, "allowed_capability_refs", ["query-template:entry"]),
    ],
)
def test_provider_baseline_and_scope_reject_hidden_reference_names(
    model: type[BaseModel], field: str, value: list[str]
) -> None:
    payload = {**SAMPLES[model], field: value}
    with pytest.raises(ValidationError, match="forbidden hint ref"):
        model.model_validate(payload)


@pytest.mark.parametrize(
    ("override", "message"),
    [
        ({"valid_model_invocation_count": 0}, "validity signals"),
        ({"offline_fallback_used": True}, "validity signals"),
        ({"hidden_truth_exposed": True}, "validity signals"),
        ({"provider_backed": False}, "validity signals"),
    ],
)
def test_valid_evaluation_requires_provider_backed_model_evidence(
    override: dict[str, object], message: str
) -> None:
    payload = {**SAMPLES[EvaluationValidity], **override}
    with pytest.raises(ValidationError, match=message):
        EvaluationValidity.model_validate(payload)


def test_invalid_evaluation_cannot_enter_capability_metrics() -> None:
    payload = {
        **SAMPLES[EvaluationValidity],
        "status": "INVALID",
        "eligible_for_capability_metrics": True,
        "reason_codes": ["MODEL_CALL_ZERO"],
    }
    with pytest.raises(ValidationError, match="only VALID"):
        EvaluationValidity.model_validate(payload)


def test_intent_compilation_result_enforces_one_of_and_matching_intent() -> None:
    with pytest.raises(ValidationError, match="forbids refinement_feedback"):
        IntentCompilationResult.model_validate(
            {
                **SAMPLES[IntentCompilationResult],
                "refinement_feedback": SAMPLES[IntentRefinementFeedback],
            }
        )

    plan = {**SAMPLES[IntentCompilationResult]["frozen_query_plan"], "intent_ref": U1}
    with pytest.raises(ValidationError, match="intent_ref does not match"):
        IntentCompilationResult.model_validate(
            {**SAMPLES[IntentCompilationResult], "frozen_query_plan": plan}
        )
