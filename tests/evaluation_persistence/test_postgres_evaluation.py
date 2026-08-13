"""Round-trip evaluation persistence against an isolated test database."""

from types import SimpleNamespace
from uuid import uuid4

import psycopg

from invst.adapters.postgres import (
    PostgresCanonicalRepository,
    PostgresEvaluationRepository,
    apply_migrations,
)
from invst.application.evaluation import (
    EvaluationService,
    ModelRuntimeConfiguration,
    StartEvaluationCommand,
)
from invst.contracts.autonomy import CaseEventKind, EvaluationInvalidReason
from invst.demo.workbench_api import PublicDatasetCatalog


def _seed_active_configuration(dsn: str) -> None:
    fixture = SimpleNamespace(
        deployment_id=uuid4(),
        data_source_instance_id=uuid4(),
        capability_snapshot_id=uuid4(),
        asset_bundle_version_id=uuid4(),
        autonomy_policy_version_id=uuid4(),
        strategy_version_ref="evaluation-persistence-v1",
        max_model_steps=12,
        max_tool_calls=16,
        max_tokens=10_000,
        max_wall_time_ms=120_000,
    )
    PostgresCanonicalRepository(dsn).seed_approved_fixture(fixture)


def _valid_model() -> ModelRuntimeConfiguration:
    return ModelRuntimeConfiguration(
        provider="test-provider",
        model_id="test-model",
        model_revision="test-revision",
        prompt_bundle_ref="prompt-bundle-v1",
        sampling_summary={"temperature": 0, "max_output_tokens": 1024},
    )


def test_new_runs_are_independent_and_case_events_resume_idempotently(
    evaluation_postgres_dsn: str,
) -> None:
    apply_migrations(evaluation_postgres_dsn)
    apply_migrations(evaluation_postgres_dsn)
    _seed_active_configuration(evaluation_postgres_dsn)
    repository = PostgresEvaluationRepository(evaluation_postgres_dsn)
    service = EvaluationService(repository, PublicDatasetCatalog(), _valid_model)
    catalog = service.list_alerts()
    descriptor = catalog.alerts[0]
    command = StartEvaluationCommand(
        provider_baseline_ref=descriptor.provider_baseline_ref,
        alert_ref=descriptor.alert_ref,
        alert_descriptor_digest=descriptor.descriptor_digest,
    )

    first = service.start_evaluation(command)
    second = service.start_evaluation(command)

    assert first.evaluation.evaluation_run_id != second.evaluation.evaluation_run_id
    assert first.evaluation.case_id != second.evaluation.case_id
    assert first.subagent_thread_id != second.subagent_thread_id
    assert first.evaluation.configuration_digest == second.evaluation.configuration_digest

    idempotent_command = StartEvaluationCommand(
        provider_baseline_ref=descriptor.provider_baseline_ref,
        alert_ref=descriptor.alert_ref,
        alert_descriptor_digest=descriptor.descriptor_digest,
        idempotency_key="explicit-run-request",
    )
    idempotent_first = service.start_evaluation(idempotent_command)
    idempotent_retry = service.start_evaluation(idempotent_command)
    assert idempotent_retry.evaluation.evaluation_run_id == (
        idempotent_first.evaluation.evaluation_run_id
    )

    initial = service.list_case_events(first.evaluation.case_id, after=0)
    assert [event.sequence for event in initial] == list(range(1, len(initial) + 1))
    cursor = initial[-1].sequence
    event = repository.record_case_event(
        evaluation_run_id=first.evaluation.evaluation_run_id,
        case_id=first.evaluation.case_id,
        kind=CaseEventKind.WAITING,
        state_version=0,
        subject_ref="provider:test-wait",
        idempotency_key="test-wait-event",
        status_code="WAITING_EXTERNAL",
    )
    duplicate = repository.record_case_event(
        evaluation_run_id=first.evaluation.evaluation_run_id,
        case_id=first.evaluation.case_id,
        kind=CaseEventKind.WAITING,
        state_version=0,
        subject_ref="provider:test-wait",
        idempotency_key="test-wait-event",
        status_code="WAITING_EXTERNAL",
    )
    assert duplicate.event_id == event.event_id
    resumed = service.list_case_events(first.evaluation.case_id, after=cursor)
    assert [item.event_id for item in resumed] == [event.event_id]

    snapshot = service.get_case_snapshot(first.evaluation.case_id)
    assert snapshot["evaluation_run_id"] == first.evaluation.evaluation_run_id
    assert snapshot["case_id"] == first.evaluation.case_id
    assert snapshot["canonical"] is not None
    assert snapshot["graph"] == {
        "entities": [],
        "facts": [],
        "relations": [],
    }
    assert snapshot["receipts"] == []
    assert snapshot["report"] is None


def test_model_configuration_failure_is_invalid_and_does_not_copy_a_report(
    evaluation_postgres_dsn: str,
) -> None:
    apply_migrations(evaluation_postgres_dsn)
    _seed_active_configuration(evaluation_postgres_dsn)
    repository = PostgresEvaluationRepository(evaluation_postgres_dsn)
    invalid_model = ModelRuntimeConfiguration(
        provider="unconfigured",
        model_id="unconfigured",
        model_revision=None,
        prompt_bundle_ref="prompt-bundle-v1",
        sampling_summary={"temperature": 0},
        invalid_reasons=(EvaluationInvalidReason.MODEL_CONFIGURATION_MISSING,),
    )
    service = EvaluationService(repository, PublicDatasetCatalog(), lambda: invalid_model)
    descriptor = service.list_alerts().alerts[0]

    started = service.start_evaluation(
        StartEvaluationCommand(
            provider_baseline_ref=descriptor.provider_baseline_ref,
            alert_ref=descriptor.alert_ref,
            alert_descriptor_digest=descriptor.descriptor_digest,
        )
    )

    assert started.evaluation.state == "INVALID"
    assert started.evaluation.validity.reason_codes == [
        EvaluationInvalidReason.MODEL_CONFIGURATION_MISSING
    ]
    snapshot = service.get_case_snapshot(started.evaluation.case_id)
    assert snapshot["canonical"] is None
    assert snapshot["report"] is None
    with psycopg.connect(evaluation_postgres_dsn) as connection:
        row = connection.execute(
            "SELECT count(*) FROM invst_core.case_record WHERE evaluation_run_id = %s",
            (started.evaluation.evaluation_run_id,),
        ).fetchone()
        assert row is not None
        case_count = row[0]
    assert case_count == 0
