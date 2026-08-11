"""Provider failures yield the activation and recover the same canonical case."""

import pytest

from invst.domain.failure import DomainFailure
from tests.integration.test_supervisor_dispatch import start_request


def test_model_timeout_creates_retry_wakeup_for_same_case(system) -> None:
    started = system.supervisor.start_alert_tracing(start_request(system))
    activation = system.repository.claim_next_wakeup("model-runner", case_id=started.case_id)
    assert activation is not None
    system.repository.begin_planning(activation["activation_id"])

    retry = system.repository.yield_activation_for_retry(
        activation["activation_id"], error_code="APITimeoutError"
    )
    resumed = system.repository.claim_next_wakeup("model-runner", case_id=started.case_id)

    assert retry["kind"] == "RETRY"
    assert system.repository.active_activation_count(started.case_id) == 1
    assert resumed is not None
    assert resumed["case_id"] == started.case_id
    assert resumed["input_phase"] == "PLANNING"


def test_conclusion_is_rejected_before_minimum_committed_rounds(system) -> None:
    started = system.supervisor.start_alert_tracing(start_request(system))
    activation = system.repository.claim_next_wakeup("model-runner", case_id=started.case_id)
    assert activation is not None
    state = system.repository.begin_planning(activation["activation_id"])

    with pytest.raises(DomainFailure) as failure:
        system.repository.request_conclusion(
            activation["activation_id"],
            expected_state_version=state["state_version"],
            minimum_rounds=2,
        )

    assert failure.value.code == "MINIMUM_EVIDENCE_ROUNDS_NOT_MET"
    assert system.repository.case_snapshot(started.case_id)["sop_phase"] == "PLANNING"
