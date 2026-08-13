"""Duplicate Worker success and duplicate Wakeup produce one canonical graph effect."""

import json
from typing import Any

from invst.adapters.postgres import MemoryCanonicalRepository
from invst.testing.system import create_test_system
from invst.workers.query.fakes import FakeReadonlyMcp
from tests.integration.test_supervisor_dispatch import start_request


def _stored_metadata(system: Any, action: dict[str, Any], suffix: str) -> dict[str, Any]:
    records = FakeReadonlyMcp().execute(action["query_plan_json"]).records
    payload = json.dumps(records, sort_keys=True, separators=(",", ":")).encode()
    object_store = system.query_worker._object_store
    stored = dict(object_store.put_immutable(key=f"case/raw/{suffix}", payload=payload))
    stored.update(
        {
            "wrapped_dek": "wrapped",
            "kek_ref": "kek:test",
            "encryption_algorithm": "FAKE_TEST_ONLY",
        }
    )
    return stored


def test_worker_retry_and_duplicate_event_do_not_duplicate_graph() -> None:
    repository = MemoryCanonicalRepository(lease_seconds=0)
    system = create_test_system(repository)
    started = system.supervisor.start_alert_tracing(start_request(system))
    system.scheduler.run_next_activation()
    first = repository.claim_next_action("worker-1")
    retry = repository.claim_next_action("worker-retry")
    assert first is not None and retry is not None

    barrier = repository.complete_action(
        attempt_id=first["attempt_id"],
        object_metadata=_stored_metadata(system, first, "a"),
        record_index=[],
    )
    repository.complete_action(
        attempt_id=retry["attempt_id"],
        object_metadata=_stored_metadata(system, retry, "b"),
        record_index=[],
    )
    system.scheduler.enqueue_duplicate(dict(barrier))
    system.scheduler.run_next_activation(case_id=started.case_id)
    system.scheduler.run_next_activation(case_id=started.case_id)

    assert {row["state"] for row in repository.rows("invst_query.query_attempt")} == {
        "SUCCEEDED",
        "DUPLICATE_SUCCESS",
    }
    assert repository.count("invst_agent.wakeup_event") == 2
    assert repository.count("invst_core.case_commit") == 2
    assert repository.count("invst_core.observed_fact") == 2
    assert repository.count("invst_core.evidence_relation") == 2
    assert repository.count("invst_core.case_outcome_effect") == 1
