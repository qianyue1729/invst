"""Hold and dependency gates precede cryptographic deletion and tombstoning."""

from datetime import UTC, datetime, timedelta

import pytest

from invst.application.ids import new_uuid7
from invst.contracts.raw import RawFragmentRequest, RawReadPrincipal
from invst.raw import RetentionWorker
from invst.raw.service import RawEvidenceBlocked
from tests.integration.test_envelope_encryption import raw_system


def test_retention_hold_dependency_partial_failure_and_final_tombstone() -> None:
    store, objects, _, _, ingestor, reader = raw_system()
    deployment_id, case_id = new_uuid7(), new_uuid7()
    now = datetime.now(UTC)
    receipt = ingestor.ingest(
        attempt_id=new_uuid7(),
        deployment_id=deployment_id,
        case_id=case_id,
        records=[{"host": "host-delete-me"}],
        schema_fingerprint="f" * 64,
        retention_until=now - timedelta(seconds=1),
    )
    worker = RetentionWorker(store, objects)
    hold_id = worker.set_hold(
        receipt.raw_object_id,
        actor_id="retention-admin",
        reason="investigation hold",
        effect_key="hold:1",
    )
    assert worker.sweep(now) == []

    worker.release_hold(hold_id)
    worker.set_dependencies(receipt.raw_object_id, active_case=True)
    assert worker.sweep(now) == []
    worker.set_dependencies(receipt.raw_object_id)
    objects.fail_delete = True
    assert worker.sweep(now) == []
    assert store.metadata[receipt.raw_object_id]["status"] == "DELETE_PENDING"
    assert store.tombstones == {}

    objects.fail_delete = False
    assert worker.sweep(now) == [receipt.raw_object_id]
    assert store.metadata[receipt.raw_object_id]["status"] == "DELETED"
    assert store.metadata[receipt.raw_object_id]["wrapped_dek"] is None
    assert receipt.raw_object_id in store.tombstones

    with pytest.raises(RawEvidenceBlocked, match="cryptographically deleted"):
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
                purpose="HUMAN_REVIEW",
            ),
            allowed_receipt_ids=frozenset({receipt.receipt_id}),
            allowed_field_paths=frozenset({"$.host"}),
        )
