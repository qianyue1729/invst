"""Per-attempt envelope encryption never persists plaintext raw responses."""

from datetime import UTC, datetime, timedelta

from invst.app.alert_tracing_agent.runtime import EphemeralRawCache
from invst.application.ids import new_uuid7
from invst.contracts.raw import RawFragmentRequest, RawReadPrincipal
from invst.raw import (
    EnvelopeRawIngestor,
    InMemoryImmutableObjectStore,
    InMemoryRawEvidenceStore,
    LocalEnvelopeKms,
    RawEvidenceReader,
)


def raw_system():
    store = InMemoryRawEvidenceStore()
    objects = InMemoryImmutableObjectStore()
    kms = LocalEnvelopeKms(b"k" * 32)
    cache = EphemeralRawCache()
    ingestor = EnvelopeRawIngestor(store, objects, kms)
    reader = RawEvidenceReader(store, objects, kms, cache)
    return store, objects, kms, cache, ingestor, reader


def test_each_attempt_has_distinct_encrypted_object_and_decrypts_only_in_cache() -> None:
    store, objects, _, cache, ingestor, reader = raw_system()
    deployment_id, case_id = new_uuid7(), new_uuid7()
    records = [{"host": {"id": "host-secret"}, "timestamp": "2026-08-11T12:00:00Z"}]
    first = ingestor.ingest(
        attempt_id=new_uuid7(),
        deployment_id=deployment_id,
        case_id=case_id,
        records=records,
        schema_fingerprint="f" * 64,
        retention_until=datetime.now(UTC) + timedelta(days=1),
    )
    second = ingestor.ingest(
        attempt_id=new_uuid7(),
        deployment_id=deployment_id,
        case_id=case_id,
        records=records,
        schema_fingerprint="f" * 64,
        retention_until=datetime.now(UTC) + timedelta(days=1),
    )
    first_meta = store.metadata[first.raw_object_id]
    second_meta = store.metadata[second.raw_object_id]

    assert first_meta["encryption_algorithm"] == "AES-256-GCM"
    assert first_meta["wrapped_dek"] != second_meta["wrapped_dek"]
    assert objects.get(first_meta["internal_object_locator"]) != objects.get(
        second_meta["internal_object_locator"]
    )
    assert b"host-secret" not in objects.get(first_meta["internal_object_locator"])

    activation_id = new_uuid7()
    handle = reader.read(
        principal=RawReadPrincipal(
            actor_id="raw-reader", deployment_id=deployment_id, roles=["RAW_EVIDENCE_READER"]
        ),
        activation_id=activation_id,
        request=RawFragmentRequest(
            case_id=case_id,
            receipt_id=first.receipt_id,
            record_selectors=["record:0"],
            field_paths=["$.host.id"],
            purpose="NORMALIZE_EVENT",
        ),
        allowed_receipt_ids=frozenset({first.receipt_id}),
        allowed_field_paths=frozenset({"$.host.id"}),
    )
    assert "internal_object_locator" not in handle.model_dump_json()
    assert "wrapped_dek" not in handle.model_dump_json()
    fragment = cache.consume(handle.fragment_handle, activation_id)
    assert "host-secret" in fragment.content_json_string
