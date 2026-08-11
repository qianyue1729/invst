"""Candidate reviews preserve independent decisions and stale-page safety."""

import os
from uuid import uuid4

import psycopg
import pytest

from invst.adapters.postgres import PostgresCanonicalRepository, apply_migrations
from invst.application.governance import CandidateOnboardingService, ReviewService
from invst.application.ids import new_uuid7
from invst.contracts.governance import (
    ReviewDisplayRefs,
    SubmitReviewDecisionsRequest,
)
from invst.domain.failure import DomainFailure
from invst.testing.system import create_test_system
from tests.integration.test_candidate_cas import adaptation
from tests.integration.test_supervisor_dispatch import start_request


def candidate_review_fixture(system):
    onboarding = CandidateOnboardingService(system.repository)
    candidate = onboarding.put_candidate(
        deployment_id=system.fixture.deployment_id,
        data_source_instance_id=system.fixture.data_source_instance_id,
        invocation_id=new_uuid7(),
        output=adaptation(system.fixture.capability_snapshot_id),
        readonly_capabilities=frozenset({"unknown.read_events"}),
    )
    started = system.supervisor.start_alert_tracing(start_request(system))
    case = dict(system.repository.case_snapshot(started.case_id))
    case.update(
        {
            "asset_mode": "CANDIDATE",
            "asset_bundle_version_id": None,
            "candidate_id": candidate.candidate_id,
            "sop_phase": "CONCLUDING",
            "lifecycle_status": "RUNNING",
        }
    )
    system.repository.seed("invst_core.case_record", started.case_id, case)
    proof_id = new_uuid7()
    system.repository.seed(
        "invst_core.conclusion_proof",
        proof_id,
        {
            "proof_id": proof_id,
            "case_id": started.case_id,
            "commit_id": case["current_commit_id"],
            "valid": True,
            "proof_digest": "d" * 64,
        },
    )
    review_service = ReviewService(system.repository)
    review = review_service.prepare(
        case_id=started.case_id,
        proof_id=proof_id,
        candidate_id=candidate.candidate_id,
        candidate_digest=candidate.content_digest,
        display_refs=ReviewDisplayRefs(
            query_summary_refs=["query:1"],
            receipt_refs=[],
            field_mapping_refs=["mapping:1"],
            failure_summary_refs=[],
        ),
        effect_key=f"review:{started.case_id}",
    )
    return onboarding, review_service, candidate, review, started


def decision_request(system, review, candidate, *, case_decision=None, asset_decision=None):
    return SubmitReviewDecisionsRequest.model_validate(
        {
            "review_session_id": review.review_session_id,
            "review_digest": review.review_digest,
            "current_candidate_digest": candidate.content_digest,
            "actor": {
                "actor_id": "reviewer-1",
                "deployment_id": system.fixture.deployment_id,
                "roles": ["CASE_REVIEWER", "ASSET_APPROVER"],
            },
            "case_escalation": case_decision,
            "asset_promotion": asset_decision,
        }
    )


def test_two_decisions_are_independent_and_duplicate_delivery_is_idempotent(system) -> None:
    _, service, candidate, review, started = candidate_review_fixture(system)
    request = decision_request(
        system,
        review,
        candidate,
        case_decision={
            "decision": "APPROVE",
            "reason": "Proof supports escalation",
            "effect_key": "case-decision:1",
        },
        asset_decision={
            "decision": "REJECT",
            "reason": "Asset needs broader validation",
            "effect_key": "asset-decision:1",
        },
    )

    first = service.submit(request)
    second = service.submit(request)

    assert first.case_decision_id == second.case_decision_id
    assert first.asset_decision_id == second.asset_decision_id
    assert first.approved_asset_version_id is None
    assert system.repository.count("invst_governance.case_escalation_decision") == 1
    assert system.repository.count("invst_governance.asset_promotion_decision") == 1
    approval_events = [
        row
        for row in system.repository.rows("invst_agent.wakeup_event")
        if row["kind"] == "APPROVAL"
    ]
    assert len(approval_events) == 1
    dispatch = system.repository.rows("invst_agent.agent_dispatch")[0]
    assert first.subagent_thread_id == dispatch["subagent_thread_id"]
    assert system.repository.case_snapshot(started.case_id)["lifecycle_status"] == "RUNNING"


def test_stale_review_is_persistently_rejected_after_candidate_overwrite(system) -> None:
    onboarding, service, candidate, review, _ = candidate_review_fixture(system)
    onboarding.put_candidate(
        deployment_id=system.fixture.deployment_id,
        data_source_instance_id=system.fixture.data_source_instance_id,
        invocation_id=new_uuid7(),
        output=adaptation(
            system.fixture.capability_snapshot_id,
            base_digest=candidate.content_digest,
            note="changed after page load",
        ),
        readonly_capabilities=frozenset({"unknown.read_events"}),
    )
    request = decision_request(
        system,
        review,
        candidate,
        case_decision={
            "decision": "APPROVE",
            "reason": "stale page",
            "effect_key": f"case-decision:{uuid4()}",
        },
    )

    with pytest.raises(DomainFailure, match="STALE_REVIEW"):
        service.submit(request)

    row = system.repository.rows("invst_governance.review_session")[0]
    assert row["status"] == "STALE"


def test_postgres_independent_decisions_and_asset_freeze_when_configured() -> None:
    dsn = os.getenv("INVST_TEST_POSTGRES_DSN")
    if not dsn:
        pytest.skip("INVST_TEST_POSTGRES_DSN is not configured")
    with psycopg.connect(dsn, autocommit=True) as connection:
        for schema in (
            "invst_governance",
            "invst_projection",
            "invst_query",
            "invst_agent",
            "invst_asset",
            "invst_audit",
            "invst_core",
        ):
            connection.execute(f"DROP SCHEMA IF EXISTS {schema} CASCADE")
    apply_migrations(dsn)
    system = create_test_system(PostgresCanonicalRepository(dsn))
    onboarding = CandidateOnboardingService(system.repository)
    candidate = onboarding.put_candidate(
        deployment_id=system.fixture.deployment_id,
        data_source_instance_id=system.fixture.data_source_instance_id,
        invocation_id=new_uuid7(),
        output=adaptation(system.fixture.capability_snapshot_id),
        readonly_capabilities=frozenset({"unknown.read_events"}),
    )
    started = system.supervisor.start_alert_tracing(start_request(system))
    proof_id = new_uuid7()
    with psycopg.connect(dsn) as connection:
        case = connection.execute(
            "SELECT current_commit_id FROM invst_core.case_record WHERE case_id = %s",
            (started.case_id,),
        ).fetchone()
        assert case is not None
        connection.execute(
            """
            UPDATE invst_core.case_record
            SET asset_mode = 'CANDIDATE', asset_bundle_version_id = NULL,
                candidate_id = %s, sop_phase = 'CONCLUDING', lifecycle_status = 'RUNNING'
            WHERE case_id = %s
            """,
            (candidate.candidate_id, started.case_id),
        )
        connection.execute(
            """
            INSERT INTO invst_core.conclusion_proof
                (proof_id, case_id, commit_id, strategy_version_ref, valid,
                 failure_codes, observed_fact_ids, receipt_ids, proof_digest,
                 verifier_version)
            VALUES (%s, %s, %s, 'candidate:test', true, '[]', '[]', '[]', %s, 'test')
            """,
            (proof_id, started.case_id, case[0], "d" * 64),
        )
    service = ReviewService(system.repository)
    review = service.prepare(
        case_id=started.case_id,
        proof_id=proof_id,
        candidate_id=candidate.candidate_id,
        candidate_digest=candidate.content_digest,
        display_refs=ReviewDisplayRefs(
            query_summary_refs=["query:1"],
            receipt_refs=[],
            field_mapping_refs=["mapping:1"],
            failure_summary_refs=[],
        ),
        effect_key="review:postgres",
    )
    result = service.submit(
        decision_request(
            system,
            review,
            candidate,
            case_decision={
                "decision": "APPROVE",
                "reason": "case evidence accepted",
                "effect_key": "case-decision:postgres",
            },
            asset_decision={
                "decision": "APPROVE",
                "reason": "asset accepted",
                "effect_key": "asset-decision:postgres",
            },
        )
    )

    assert result.case_decision_id is not None
    assert result.asset_decision_id is not None
    assert result.approved_asset_version_id is not None
    assert system.repository.count("invst_governance.case_escalation_decision") == 1
    assert system.repository.count("invst_governance.asset_promotion_decision") == 1
