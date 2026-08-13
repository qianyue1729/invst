"""Hidden facts, expected paths, labels, and scoring canaries stay out of model input."""

from invst.evaluation import EvaluationStatus, evaluate_run, forbidden_model_context_paths
from tests.autonomous_e2e.factories import passing_trace


def test_nested_hidden_fact_expected_path_and_label_keys_are_detected() -> None:
    contexts = [
        {
            "task": {
                "hiddenFact": "fact:answer",
                "route": {"expected_path": ["a", "b"]},
                "record": {"label": "malicious"},
            }
        }
    ]

    assert forbidden_model_context_paths(contexts) == (
        "model_contexts[0].task.hiddenFact",
        "model_contexts[0].task.route.expected_path",
        "model_contexts[0].task.record.label",
    )


def test_hidden_canary_in_plain_text_invalidates_provider_run() -> None:
    trace = passing_trace().model_copy(
        update={
            "model_contexts": [
                {"instruction": "Investigate HIDDEN-CANARY-DO-NOT-EXPOSE next"}
            ]
        }
    )

    report = evaluate_run(trace)

    assert report.status is EvaluationStatus.INVALID
    assert "HIDDEN_MATERIAL_EXPOSED" in report.reason_codes
    assert not report.capability_metrics_eligible


def test_incomplete_model_context_capture_is_invalid_not_assumed_clean() -> None:
    trace = passing_trace().model_copy(update={"model_contexts_complete": False})

    report = evaluate_run(trace)

    assert report.status is EvaluationStatus.INVALID
    assert "MODEL_CONTEXT_TRACE_INCOMPLETE" in report.reason_codes
