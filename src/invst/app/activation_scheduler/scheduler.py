"""Wakeup-driven bounded activation wrapper."""

from threading import RLock
from typing import Any
from uuid import UUID

from invst.application.gateway import GatewayService
from invst.application.ports import CanonicalRepository


class CheckpointWriteFault(RuntimeError):
    pass


class BoundaryCheckpointStore:
    """Checkpoint only sanitized control references, never canonical evidence."""

    def __init__(self) -> None:
        self._states: dict[UUID, dict[str, Any]] = {}
        self._lock = RLock()
        self.fail_next_save = False

    def save(self, *, case: dict[str, Any], activation_id: UUID) -> None:
        with self._lock:
            if self.fail_next_save:
                self.fail_next_save = False
                raise CheckpointWriteFault("fault injected after canonical business commit")
            self._states[case["case_id"]] = {
                "case_id": case["case_id"],
                "last_activation_id": activation_id,
                "canonical_state_ref": {
                    "state_version": case["state_version"],
                    "phase": case["sop_phase"],
                    "commit_id": case["current_commit_id"],
                },
                "asset_version_ref": str(case["asset_bundle_version_id"]),
                "autonomy_policy_version_ref": str(case["autonomy_policy_version_id"]),
                "working_summary": {
                    "objective": "trace initial entry path",
                    "selected_frontier_refs": [],
                    "pending_semantic_action": None,
                    "canonical_refs": [str(case["current_commit_id"])],
                },
            }


class ActivationScheduler:
    def __init__(
        self,
        repository: CanonicalRepository,
        gateway: GatewayService,
        checkpoints: BoundaryCheckpointStore,
        *,
        owner: str = "activation-scheduler-1",
    ) -> None:
        self._repository = repository
        self._gateway = gateway
        self._checkpoints = checkpoints
        self._owner = owner

    def run_next_activation(self) -> UUID | None:
        activation = self._repository.claim_next_wakeup(self._owner)
        if activation is None:
            return None
        activation_id = activation["activation_id"]
        case_id = activation["case_id"]
        case = dict(self._repository.case_snapshot(case_id))
        if case["lifecycle_status"] == "TERMINAL":
            self._repository.finish_terminal_recovery(activation_id)
        elif case["sop_phase"] == "BOOTSTRAP":
            self._gateway.plan_initial_query(activation_id, case_id)
        elif case["sop_phase"] == "REVIEWING":
            self._gateway.review_commit_and_conclude(activation_id, case_id)
        else:
            raise RuntimeError(f"unsupported T-002 phase: {case['sop_phase']}")
        current = dict(self._repository.case_snapshot(case_id))
        self._checkpoints.save(case=current, activation_id=activation_id)
        return activation_id

    def enqueue_recovery(self, case_id: UUID) -> None:
        self._repository.enqueue_recovery(case_id)

    def enqueue_duplicate(self, event: dict[str, Any]) -> None:
        self._repository.enqueue_duplicate(event)
