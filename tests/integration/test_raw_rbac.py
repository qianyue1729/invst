"""Raw evidence permission is independent from asset governance permission."""

from datetime import UTC, datetime, timedelta

import pytest

from invst.application.ids import new_uuid7
from invst.contracts.raw import RawFragmentRequest, RawReadPrincipal
from invst.raw.service import RawEvidenceBlocked
from tests.integration.test_envelope_encryption import raw_system


def test_asset_approver_without_raw_role_is_denied_and_audited() -> None:
    store, _, _, _, ingestor, reader = raw_system()
    deployment_id, case_id = new_uuid7(), new_uuid7()
    receipt = ingestor.ingest(
        attempt_id=new_uuid7(),
        deployment_id=deployment_id,
        case_id=case_id,
        records=[{"password": "never-log-this"}],
        schema_fingerprint="f" * 64,
        retention_until=datetime.now(UTC) + timedelta(days=1),
    )
    request = RawFragmentRequest(
        case_id=case_id,
        receipt_id=receipt.receipt_id,
        record_selectors=["record:0"],
        field_paths=["$.password"],
        purpose="HUMAN_REVIEW",
    )

    with pytest.raises(PermissionError, match="permission denied"):
        reader.read(
            principal=RawReadPrincipal(
                actor_id="asset-approver",
                deployment_id=deployment_id,
                roles=["ASSET_APPROVER"],
            ),
            activation_id=new_uuid7(),
            request=request,
            allowed_receipt_ids=frozenset({receipt.receipt_id}),
            allowed_field_paths=frozenset({"$.password"}),
        )

    assert store.access_audit[-1]["result"] == "DENIED"
    assert "never-log-this" not in store.diagnostic_text()


def test_kms_outage_blocks_read_without_plaintext_fallback() -> None:
    store, _, kms, _, ingestor, reader = raw_system()
    deployment_id, case_id = new_uuid7(), new_uuid7()
    receipt = ingestor.ingest(
        attempt_id=new_uuid7(),
        deployment_id=deployment_id,
        case_id=case_id,
        records=[{"host": "host-secret"}],
        schema_fingerprint="f" * 64,
        retention_until=datetime.now(UTC) + timedelta(days=1),
    )
    kms.available = False

    with pytest.raises(RawEvidenceBlocked, match="plaintext fallback is forbidden"):
        reader.read(
            principal=RawReadPrincipal(
                actor_id="raw-reader",
                deployment_id=deployment_id,
                roles=["RAW_EVIDENCE_READER"],
            ),
            activation_id=new_uuid7(),
            request=RawFragmentRequest(
                case_id=case_id,
                receipt_id=receipt.receipt_id,
                record_selectors=["record:0"],
                field_paths=["$.host"],
                purpose="RESOLVE_FIELD_AMBIGUITY",
            ),
            allowed_receipt_ids=frozenset({receipt.receipt_id}),
            allowed_field_paths=frozenset({"$.host"}),
        )

    assert store.access_audit[-1]["result"] == "BLOCKED"
