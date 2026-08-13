"""HTTP boundary tests do not require a live PostgreSQL server."""

import json
from datetime import UTC, datetime
from uuid import UUID, uuid4

from starlette.testclient import TestClient

from invst.application.evaluation import (
    CatalogIdentity,
    EvaluationStartResult,
    ProviderCatalogSnapshot,
)
from invst.application.ids import canonical_digest
from invst.contracts.autonomy import (
    EvaluationRun,
    EvaluationValidity,
    EvaluationValidityStatus,
)
from invst.demo.dataset import load_public_dataset
from invst.demo.workbench_api import build_provider_catalog, create_app


def _evaluation(catalog: ProviderCatalogSnapshot) -> EvaluationRun:
    now = datetime.now(UTC)
    descriptor = catalog.alerts[0]
    return EvaluationRun.model_validate(
        {
            "evaluation_run_id": uuid4(),
            "task_id": uuid4(),
            "case_id": uuid4(),
            "provider_baseline_ref": catalog.baseline.provider_baseline_ref,
            "alert_ref": descriptor.alert_ref,
            "alert_descriptor_digest": descriptor.descriptor_digest,
            "mode": "PROVIDER_BACKED",
            "model_provider": "test-provider",
            "model_id": "test-model",
            "prompt_bundle_ref": "prompt-v1",
            "autonomy_policy_version_ref": "policy-v1",
            "asset_ref": {"mode": "APPROVED", "version_or_digest": "asset-v1"},
            "capability_snapshot_ref": catalog.baseline.capability_snapshot_ref,
            "budget_config_digest": canonical_digest({"budget": 1}),
            "sampling_config_digest": canonical_digest({"temperature": 0}),
            "configuration_digest": canonical_digest({"configuration": 1}),
            "state": "RUNNING",
            "created_at": now,
            "started_at": now,
            "validity": EvaluationValidity(
                status=EvaluationValidityStatus.PENDING,
                provider_backed=True,
                valid_model_invocation_count=0,
                offline_fallback_used=False,
                hidden_truth_exposed=False,
                configuration_digest_matches=True,
                eligible_for_capability_metrics=False,
            ),
        }
    )


class FakeEvaluationService:
    def __init__(self) -> None:
        identity = CatalogIdentity(uuid4(), uuid4())
        self.catalog = build_provider_catalog(load_public_dataset(), identity)
        self.evaluation = _evaluation(self.catalog)
        self.subagent_thread_id = uuid4()
        self.start_calls = 0

    def list_alerts(self) -> ProviderCatalogSnapshot:
        return self.catalog

    def start_evaluation(self, _command: object) -> EvaluationStartResult:
        self.start_calls += 1
        return EvaluationStartResult(self.evaluation, self.subagent_thread_id, "QUEUED")

    def get_evaluation(self, _evaluation_run_id: UUID) -> EvaluationRun:
        return self.evaluation

    def list_case_events(self, _case_id: UUID, *, after: int):
        assert after == 0
        return []

    def get_case_snapshot(self, case_id: UUID):
        return {
            "contract_version": "workbench-case-snapshot.v1",
            "evaluation_run_id": self.evaluation.evaluation_run_id,
            "case_id": case_id,
            "event_cursor": 0,
            "canonical": None,
            "tree": None,
            "graph": None,
            "report": None,
        }


def test_http_catalog_uses_shared_provider_contracts() -> None:
    service = FakeEvaluationService()
    client = TestClient(create_app(service))  # type: ignore[arg-type]

    response = client.get("/workbench/alerts")

    assert response.status_code == 200
    assert response.json()["provider_baseline"]["content_digest"]
    assert response.json()["alerts"][0]["descriptor_digest"]
    rendered = json.dumps(response.json())
    assert "evidence_rounds" not in rendered
    assert "expected_observation_ref" not in rendered
    assert "hidden_truth" not in rendered
    assert "offline_fallback" not in rendered


def test_post_rejects_all_caller_supplied_investigation_scope() -> None:
    service = FakeEvaluationService()
    client = TestClient(create_app(service))  # type: ignore[arg-type]
    descriptor = service.catalog.alerts[0]
    base = {
        "provider_baseline_ref": descriptor.provider_baseline_ref,
        "alert_ref": descriptor.alert_ref,
        "alert_descriptor_digest": descriptor.descriptor_digest,
    }

    forbidden_overrides = {
        "allowed_time_range": {"start": "2026-01-01T00:00:00Z"},
        "initial_entities": [{"entity_type": "HOST", "canonical_value": "chosen"}],
        "data_sources": ["chosen-source"],
        "investigation_answer": "chosen conclusion",
    }
    for field, value in forbidden_overrides.items():
        response = client.post("/workbench/evaluations", json={**base, field: value})
        assert response.status_code == 422, field

    assert service.start_calls == 0


def test_http_start_and_read_routes_expose_new_run_identifiers() -> None:
    service = FakeEvaluationService()
    client = TestClient(create_app(service))  # type: ignore[arg-type]
    descriptor = service.catalog.alerts[0]
    response = client.post(
        "/workbench/evaluations",
        json={
            "provider_baseline_ref": descriptor.provider_baseline_ref,
            "alert_ref": descriptor.alert_ref,
            "alert_descriptor_digest": descriptor.descriptor_digest,
        },
    )

    assert response.status_code == 202
    body = response.json()
    assert body["evaluation_run_id"] == str(service.evaluation.evaluation_run_id)
    assert body["case_id"] == str(service.evaluation.case_id)
    assert body["subagent_thread_id"] == str(service.subagent_thread_id)

    evaluation = client.get(f"/workbench/evaluations/{body['evaluation_run_id']}")
    assert evaluation.status_code == 200
    events = client.get(f"/workbench/cases/{body['case_id']}/events?after=0")
    assert events.json()["next_cursor"] == 0
    snapshot = client.get(f"/workbench/cases/{body['case_id']}/snapshot")
    assert snapshot.json()["report"] is None
