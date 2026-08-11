"""Promotion freezes content and revocation is forward-only for new loads."""

from tests.integration.test_review_decisions import (
    candidate_review_fixture,
    decision_request,
)


def test_promoted_asset_can_be_revoked_without_repinning_active_case(system) -> None:
    _, service, candidate, review, started = candidate_review_fixture(system)
    result = service.submit(
        decision_request(
            system,
            review,
            candidate,
            asset_decision={
                "decision": "APPROVE",
                "reason": "Schema and recipe passed review",
                "effect_key": "asset-decision:approve",
            },
        )
    )
    assert result.approved_asset_version_id is not None
    pinned_before = system.repository.case_snapshot(started.case_id)["candidate_id"]

    service.revoke_asset(
        result.approved_asset_version_id,
        actor_id="asset-admin-1",
        reason="Forward revocation drill",
        effect_key="asset-revoke:1",
    )

    loaded = service.load_approved_asset(system.fixture.deployment_id)
    assert loaded is not None
    assert loaded["asset_bundle_version_id"] != result.approved_asset_version_id
    assert system.repository.case_snapshot(started.case_id)["candidate_id"] == pinned_before
