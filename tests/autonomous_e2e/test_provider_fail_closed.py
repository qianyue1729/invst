"""Provider setup and invocation failures can never become a passing evaluation."""

from pathlib import Path

import pytest

from invst.demo.graph import OfflineDemoChatModel
from invst.evaluation import (
    EvaluationStatus,
    ProviderOutcome,
    classify_provider_error,
    evaluate_run,
)
from invst.release import unknown_evidence_eval
from tests.autonomous_e2e.factories import passing_trace


class ForbiddenError(RuntimeError):
    status_code = 403


@pytest.mark.parametrize(
    ("error", "outcome"),
    [
        (RuntimeError("OPENAI_API_KEY is required"), ProviderOutcome.CONFIGURATION_MISSING),
        (ForbiddenError("forbidden"), ProviderOutcome.HTTP_403),
        (TimeoutError("provider timed out"), ProviderOutcome.TIMEOUT),
    ],
)
def test_provider_error_classification_is_fail_closed(
    error: BaseException, outcome: ProviderOutcome
) -> None:
    assert classify_provider_error(error) is outcome


@pytest.mark.parametrize(
    ("outcome", "expected_status"),
    [
        (ProviderOutcome.CONFIGURATION_MISSING, EvaluationStatus.INVALID),
        (ProviderOutcome.HTTP_403, EvaluationStatus.FAILED),
        (ProviderOutcome.TIMEOUT, EvaluationStatus.FAILED),
        (ProviderOutcome.ERROR, EvaluationStatus.FAILED),
    ],
)
def test_missing_403_timeout_and_provider_error_never_pass(
    outcome: ProviderOutcome, expected_status: EvaluationStatus
) -> None:
    trace = passing_trace().model_copy(update={"provider_outcome": outcome})

    report = evaluate_run(trace)

    assert report.status is expected_status
    assert not report.capability_metrics_eligible


def test_zero_provider_calls_is_invalid() -> None:
    trace = passing_trace().model_copy(update={"model_invocations": []})

    report = evaluate_run(trace)

    assert report.status is EvaluationStatus.INVALID
    assert "MODEL_CALL_ZERO" in report.reason_codes
    assert not report.capability_metrics_eligible


def test_ci_path_refuses_offline_model_without_opening_postgres_or_network(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(
        unknown_evidence_eval,
        "_load_model",
        lambda: (OfflineDemoChatModel(), "offlinedemochatmodel:invst-offline-demo"),
    )
    output = tmp_path / "offline-refused.json"

    payload = unknown_evidence_eval.run_evaluation(
        dsn="postgresql://must-not-be-opened.invalid/db", output=output
    )

    assert payload["evaluation"]["status"] == "INVALID"  # type: ignore[index]
    assert output.is_file()
    assert "OFFLINE_FALLBACK_ATTEMPTED" in output.read_text(encoding="utf-8")
