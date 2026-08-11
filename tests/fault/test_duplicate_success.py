"""The first valid receipt wins while every real call remains accounted."""

import os

import psycopg
import pytest

from invst.adapters.postgres import (
    MemoryCanonicalRepository,
    PostgresCanonicalRepository,
    apply_migrations,
)
from invst.testing.system import create_test_system
from tests.integration.test_supervisor_dispatch import start_request


def metadata(suffix: str) -> dict[str, object]:
    return {
        "internal_object_locator": f"case/raw/{suffix}",
        "plaintext_sha256": suffix * 64,
        "ciphertext_sha256": "c" * 64,
        "size_bytes": 100,
        "schema_fingerprint": "f" * 64,
        "wrapped_dek": "wrapped",
        "kek_ref": "kek:test",
        "encryption_algorithm": "FAKE_TEST_ONLY",
    }


def test_late_success_is_audited_but_cannot_replace_canonical_receipt() -> None:
    repository = MemoryCanonicalRepository(lease_seconds=0)
    system = create_test_system(repository)
    system.supervisor.start_alert_tracing(start_request(system))
    system.scheduler.run_next_activation()
    first = repository.claim_next_action("worker-1")
    second = repository.claim_next_action("worker-2")
    assert first is not None and second is not None

    repository.complete_action(
        attempt_id=first["attempt_id"], object_metadata=metadata("a"), record_index=[]
    )
    canonical = repository.rows("invst_query.query_action")[0]["canonical_receipt_id"]
    repository.complete_action(
        attempt_id=second["attempt_id"], object_metadata=metadata("b"), record_index=[]
    )

    assert repository.rows("invst_query.query_action")[0]["canonical_receipt_id"] == canonical
    assert {row["state"] for row in repository.rows("invst_query.query_attempt")} == {
        "SUCCEEDED",
        "DUPLICATE_SUCCESS",
    }
    assert repository.count("invst_query.receipt") == 2
    assert repository.count("invst_agent.wakeup_event") == 2  # CASE_STARTED + one barrier


def test_postgres_late_success_cannot_replace_canonical_receipt_when_configured() -> None:
    dsn = os.getenv("INVST_TEST_POSTGRES_DSN")
    if not dsn:
        pytest.skip("INVST_TEST_POSTGRES_DSN is not configured")
    with psycopg.connect(dsn, autocommit=True) as connection:
        schemas = (
            "invst_projection",
            "invst_query",
            "invst_agent",
            "invst_asset",
            "invst_audit",
            "invst_core",
        )
        for schema in schemas:
            connection.execute(f"DROP SCHEMA IF EXISTS {schema} CASCADE")
    apply_migrations(dsn)
    repository = PostgresCanonicalRepository(dsn, lease_seconds=0)
    system = create_test_system(repository)
    system.supervisor.start_alert_tracing(start_request(system))
    system.scheduler.run_next_activation()
    first = repository.claim_next_action("worker-1")
    second = repository.claim_next_action("worker-2")
    assert first is not None and second is not None

    repository.complete_action(
        attempt_id=first["attempt_id"], object_metadata=metadata("a"), record_index=[]
    )
    canonical = repository.rows("invst_query.query_action")[0]["canonical_receipt_id"]
    repository.complete_action(
        attempt_id=second["attempt_id"], object_metadata=metadata("b"), record_index=[]
    )

    assert repository.rows("invst_query.query_action")[0]["canonical_receipt_id"] == canonical
    assert {row["state"] for row in repository.rows("invst_query.query_attempt")} == {
        "SUCCEEDED",
        "DUPLICATE_SUCCESS",
    }
    assert repository.count("invst_query.receipt") == 2
