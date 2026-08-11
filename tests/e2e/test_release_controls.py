"""Shadow and automatic escalation controls are fail closed and version pinned."""

from datetime import UTC, datetime

from invst.application.ids import new_uuid7
from invst.release import AutoEscalationGate, ShadowComparator
from tests.integration.test_supervisor_dispatch import start_request


def test_auto_escalation_requires_exact_approved_allowlisted_version(system) -> None:
    allowed = system.fixture.asset_bundle_version_id
    gate = AutoEscalationGate(True, frozenset({allowed}))

    assert gate.allows(
        asset_mode="APPROVED",
        asset_bundle_version_id=allowed,
        asset_status="APPROVED",
        proof_valid=True,
    )
    assert not gate.allows(
        asset_mode="APPROVED",
        asset_bundle_version_id=new_uuid7(),
        asset_status="APPROVED",
        proof_valid=True,
    )
    assert not gate.allows(
        asset_mode="CANDIDATE",
        asset_bundle_version_id=None,
        asset_status="APPROVED",
        proof_valid=True,
    )
    assert not AutoEscalationGate(False, frozenset({allowed})).allows(
        asset_mode="APPROVED",
        asset_bundle_version_id=allowed,
        asset_status="APPROVED",
        proof_valid=True,
    )


def test_shadow_comparison_has_no_alert_side_effect(system) -> None:
    before = system.alert_adapter.escalation_count
    comparison = ShadowComparator().compare(
        case_id=new_uuid7(),
        report={
            "result": "SUCCEEDED",
            "fact_refs": [str(new_uuid7())],
            "receipt_refs": [str(new_uuid7())],
        },
        analyst_result="SUCCEEDED",
    )

    assert comparison.agrees
    assert comparison.external_effect_count == 0
    assert system.alert_adapter.escalation_count == before == 0


def test_autonomy_policy_upgrade_does_not_hot_switch_active_case(system) -> None:
    first = system.supervisor.start_alert_tracing(start_request(system))
    pinned = system.repository.case_snapshot(first.case_id)["autonomy_policy_version_id"]
    next_policy_id = new_uuid7()
    system.repository.seed(
        "invst_agent.autonomy_policy_version",
        next_policy_id,
        {
            "autonomy_policy_version_id": next_policy_id,
            "deployment_id": system.fixture.deployment_id,
            "version": "autonomy-v2",
            "content_digest": "a" * 64,
            "status": "ACTIVE",
            "created_at": datetime(2026, 8, 12, tzinfo=UTC),
        },
    )

    assert system.repository.case_snapshot(first.case_id)["autonomy_policy_version_id"] == pinned
    second_request = start_request(system).model_copy(
        update={"alert_external_ref": "alert-policy-v2"}
    )
    second = system.supervisor.start_alert_tracing(second_request)
    assert (
        system.repository.case_snapshot(second.case_id)["autonomy_policy_version_id"]
        == next_policy_id
    )
