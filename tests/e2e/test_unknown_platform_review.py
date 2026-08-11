"""Unknown-platform candidate provenance reaches a human gate, not an effect."""

from datetime import UTC, datetime, timedelta

from invst.application.governance import CandidateOnboardingService, ReviewService
from invst.application.ids import new_uuid7
from invst.application.orchestration import (
    BudgetView,
    DeclarativeQueryRecipe,
    InProcessIntentCompilerClient,
    ReferenceIntentCompiler,
)
from invst.contracts.compiler import CompiledQueryPlan, IntentCompilerRequest
from tests.integration.test_candidate_cas import adaptation
from tests.integration.test_review_decisions import (
    candidate_review_fixture,
    decision_request,
)
from tests.integration.test_supervisor_dispatch import start_request


def test_candidate_digest_is_pinned_in_plan_and_requires_case_approval(system) -> None:
    _, service, candidate, review, _ = candidate_review_fixture(system)
    now = datetime(2026, 8, 11, 12, tzinfo=UTC)
    request = IntentCompilerRequest.model_validate(
        {
            "case_id": review.case_id,
            "round_id": new_uuid7(),
            "intent_ref": new_uuid7(),
            "intent": {
                "client_ref": "intent:unknown",
                "gap_ref": new_uuid7(),
                "target_entities": [
                    {"entity_type": "HOST", "canonical_value": "host-a", "source_ref": "alert:1"}
                ],
                "relation_or_activity": "network_connection",
                "time_semantics": {"start": now, "end": now + timedelta(hours=1)},
                "expected_evidence_types": ["NETWORK_EVENT"],
                "reason": "Trace unknown platform path",
                "priority": 1,
                "narrowing_claim": {"narrowed_dimensions": [], "unchanged_dimensions": []},
            },
            "parent_intent_and_feedback": {},
            "asset_ref": {
                "mode": "CANDIDATE",
                "version_or_digest": candidate.content_digest,
            },
            "capability_snapshot_ref": system.fixture.capability_snapshot_id,
            "connection_constraint_ref": "connection:readonly",
            "budget_view_ref": "budget:candidate",
        }
    )
    recipe = DeclarativeQueryRecipe(
        relation_or_activity="network_connection",
        capability_ref="unknown.read_events",
        schema_fingerprint="f" * 64,
        declaration_ref="capability:readonly",
        result_schema_ref="schema:unknown-events",
        fixed_arguments={"read_only": True},
        max_results=10,
    )
    compiler = InProcessIntentCompilerClient(
        ReferenceIntentCompiler(
            {"network_connection": recipe},
            lambda _ref: BudgetView(10, 100, 1_000_000, 100),
        )
    )

    response = compiler.compile(request)

    assert isinstance(response.root, CompiledQueryPlan)
    assert response.root.query_plan.asset_ref.mode == "CANDIDATE"
    assert response.root.query_plan.asset_ref.version_or_digest == candidate.content_digest
    assert system.repository.count("invst_core.case_outcome_effect") == 0

    approved = service.submit(
        decision_request(
            system,
            review,
            candidate,
            case_decision={
                "decision": "APPROVE",
                "reason": "Candidate evidence is sufficient for this case",
                "effect_key": "case-decision:unknown-platform",
            },
        )
    )
    assert approved.case_decision_id is not None
    assert system.repository.count("invst_core.case_outcome_effect") == 0


def test_missing_approved_asset_starts_in_adapting_with_minimal_human_interrupt(system) -> None:
    onboarding = CandidateOnboardingService(system.repository)
    candidate = onboarding.put_candidate(
        deployment_id=system.fixture.deployment_id,
        data_source_instance_id=system.fixture.data_source_instance_id,
        invocation_id=new_uuid7(),
        output=adaptation(system.fixture.capability_snapshot_id),
        readonly_capabilities=frozenset({"unknown.read_events"}),
    )
    ReviewService(system.repository).revoke_asset(
        system.fixture.asset_bundle_version_id,
        actor_id="asset-admin",
        reason="force candidate onboarding",
        effect_key="revoke:baseline",
    )
    request = start_request(system).model_copy(update={"alert_external_ref": "alert-unknown-2"})

    started = system.supervisor.start_alert_tracing(request)
    case = system.repository.case_snapshot(started.case_id)

    assert case["asset_mode"] == "CANDIDATE"
    assert case["candidate_id"] == candidate.candidate_id
    assert case["sop_phase"] == "ADAPTING"

    _, service, _, review, _ = candidate_review_fixture(system)
    interrupt = service.human_wait_interrupt(review).model_dump(mode="json")
    assert set(interrupt) == {
        "contract_version",
        "case_id",
        "review_session_id",
        "state_version",
    }
