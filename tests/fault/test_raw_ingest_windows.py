"""The object/DB crash window is recoverable from a bounded ingest journal."""

from datetime import UTC, datetime, timedelta

import pytest

from invst.application.ids import new_uuid7
from invst.raw.service import InjectedRawIngestCrash
from tests.integration.test_envelope_encryption import raw_system


def test_crash_after_upload_recovers_same_attempt_without_raw_in_diagnostics() -> None:
    store, objects, _, _, ingestor, _ = raw_system()
    deployment_id, case_id, attempt_id = new_uuid7(), new_uuid7(), new_uuid7()
    marker = "raw-crash-window-secret"

    with pytest.raises(InjectedRawIngestCrash):
        ingestor.ingest(
            attempt_id=attempt_id,
            deployment_id=deployment_id,
            case_id=case_id,
            records=[{"message": marker}],
            schema_fingerprint="f" * 64,
            retention_until=datetime.now(UTC) + timedelta(days=1),
            fail_after_upload=True,
        )

    journal = next(iter(store.journals.values()))
    assert journal["attempt_id"] == attempt_id
    assert journal["state"] == "OBJECT_STORED"
    assert objects.contains(journal["object_key"])
    assert marker not in store.diagnostic_text()

    recovered = ingestor.recover()
    assert len(recovered) == 1
    assert recovered[0].attempt_id == attempt_id
    assert next(iter(store.journals.values()))["state"] == "RECEIPT_LINKED"
    assert ingestor.recover() == []


def test_conditional_object_put_rejects_overwrite() -> None:
    _, objects, _, _, _, _ = raw_system()
    objects.put_if_absent("raw/key", b"ciphertext-one")
    with pytest.raises(FileExistsError, match="immutable object key"):
        objects.put_if_absent("raw/key", b"ciphertext-two")
