"""Executable xfail specifications for core defects outside this change boundary."""

import json
from datetime import timedelta
from pathlib import Path
from typing import Any, cast
from uuid import UUID, uuid4

import pytest

from invst.app.alert_tracing_agent import RepositoryStateProvider
from invst.app.alert_tracing_agent.runtime import ActivationRuntimeContext
from invst.demo.dataset import load_public_dataset
from invst.demo.multiround import DemoFileObjectStore, PublicDatasetDemoGateway
from invst.evaluation import forbidden_query_plan_paths
from invst.testing.system import create_test_system
from tests.integration.test_supervisor_dispatch import start_request


def _provider_gateway(tmp_path: Path):
    system = create_test_system()
    gateway = PublicDatasetDemoGateway(
        repository=cast(Any, system.repository),
        dataset=load_public_dataset(),
        object_store=DemoFileObjectStore(tmp_path / "raw"),
        strategy_version_ref=system.fixture.strategy_version_ref,
        provider_backed=True,
    )
    return system, gateway


@pytest.mark.xfail(
    strict=True,
    reason=(
        "core provider compiler still injects exclude_observation_refs; production code is "
        "outside this evaluation-only change boundary"
    ),
)
def test_provider_query_plan_has_no_prearranged_observation_refs(tmp_path: Path) -> None:
    system, gateway = _provider_gateway(tmp_path)
    started = system.supervisor.start_alert_tracing(start_request(system))
    activation = system.repository.claim_next_wakeup("autonomy-eval", case_id=started.case_id)
    assert activation is not None
    activation_id = UUID(str(activation["activation_id"]))
    case = system.repository.begin_planning(activation_id)
    context = ActivationRuntimeContext(
        case_id=started.case_id,
        activation_id=activation_id,
        state_provider=RepositoryStateProvider(
            system.repository, activation_id=activation_id
        ),
        model_steps_remaining=4,
        tool_calls_remaining=8,
        wall_time_ms_remaining=10_000,
        expected_state_version=int(case["state_version"]),
    )
    gateway.submit_intents(
        {
            "contract_version": "frontier-planning-output.v1",
            "decision": "PROPOSE_INTENTS",
            "branch_assessments": [],
            "intents": [
                {
                    "contract_version": "investigation-intent.v1",
                    "client_ref": "intent:blackbox-core-gap",
                    "gap_ref": str(uuid4()),
                    "target_entities": [
                        {
                            "entity_type": "HOST",
                            "canonical_value": "host-a",
                            "source_ref": "provider-alert:test",
                        }
                    ],
                    "relation_or_activity": "network connection",
                    "time_semantics": {
                        "start": case["allowed_time_start"],
                        "end": case["allowed_time_end"] - timedelta(seconds=1),
                    },
                    "expected_evidence_types": ["network event"],
                    "reason": "test a model-authored bounded intent",
                    "priority": 1,
                    "narrowing_claim": {
                        "narrowed_dimensions": [],
                        "unchanged_dimensions": [],
                    },
                }
            ],
            "conclusion_request": None,
        },
        context,
    )
    action = next(
        item
        for item in system.repository.rows("invst_query.query_action")
        if item["case_id"] == started.case_id
    )

    assert forbidden_query_plan_paths(action["query_plan_json"]) == ()


@pytest.mark.xfail(
    strict=True,
    reason=(
        "core provider task still exposes fixed evidence-frontier counts; production code is "
        "outside this evaluation-only change boundary"
    ),
)
def test_provider_model_context_has_no_preset_frontier_counters(tmp_path: Path) -> None:
    system, gateway = _provider_gateway(tmp_path)
    started = system.supervisor.start_alert_tracing(start_request(system))

    task = gateway.task_for_activation(started.case_id)
    payload = json.loads(task.split("TRUSTED_DEMO_TASK=", maxsplit=1)[1])

    assert {
        "available_evidence_frontiers",
        "remaining_evidence_frontiers",
    }.isdisjoint(payload)
