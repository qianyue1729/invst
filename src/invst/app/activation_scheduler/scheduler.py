"""Wakeup-driven bounded activation wrapper and production phase router."""

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from threading import RLock
from typing import Any, Protocol
from uuid import UUID

from invst.app.alert_tracing_agent.runner import DeepAgentActivationRunner
from invst.app.alert_tracing_agent.runtime import (
    ActivationRuntimeContext,
    sanitized_checkpoint_summary,
)
from invst.application.gateway import GatewayService
from invst.application.ports import CanonicalRepository
from invst.contracts.enums import SopPhase
from invst.contracts.skills import ActivationFinal


class CheckpointWriteFault(RuntimeError):
    pass


class BoundaryCheckpointStore:
    """Checkpoint only sanitized control references, never canonical evidence."""

    def __init__(self) -> None:
        self._states: dict[UUID, dict[str, Any]] = {}
        self._lock = RLock()
        self.fail_next_save = False

    def save(
        self,
        *,
        case: dict[str, Any],
        activation_id: UUID,
        working_summary: Mapping[str, Any] | None = None,
    ) -> None:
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
                "working_summary": sanitized_checkpoint_summary(
                    working_summary
                    or {
                        "objective": "trace initial entry path",
                        "selected_frontier_refs": [],
                        "pending_semantic_action": None,
                        "canonical_refs": [str(case["current_commit_id"])],
                    }
                ),
            }


@dataclass(frozen=True, slots=True)
class ActivationProgramResult:
    final: ActivationFinal
    input_tokens: int
    output_tokens: int
    wall_time_ms: int = 0


class BoundedActivationProgram(Protocol):
    def run(
        self, *, activation: Mapping[str, Any], case: Mapping[str, Any]
    ) -> ActivationProgramResult: ...


class DeepAgentActivationProgram:
    """Application adapter that creates one bounded context and invokes the Agent runner."""

    def __init__(
        self,
        runner: DeepAgentActivationRunner,
        *,
        context_factory: Callable[[Mapping[str, Any], Mapping[str, Any]], ActivationRuntimeContext],
        task_factory: Callable[[UUID], str],
    ) -> None:
        self._runner = runner
        self._context_factory = context_factory
        self._task_factory = task_factory

    def run(
        self, *, activation: Mapping[str, Any], case: Mapping[str, Any]
    ) -> ActivationProgramResult:
        context = self._context_factory(activation, case)
        initial_wall_time_ms = context.wall_time_ms_remaining
        final = self._runner.run(
            task=self._task_factory(UUID(str(case["case_id"]))), context=context
        )
        return ActivationProgramResult(
            final=final,
            input_tokens=context.input_tokens_used,
            output_tokens=context.output_tokens_used,
            wall_time_ms=max(0, initial_wall_time_ms - context.wall_time_ms_remaining),
        )


@dataclass(frozen=True, slots=True)
class ActivationExecution:
    activation_id: UUID
    case_id: UUID
    input_phase: str
    input_state_version: int
    output_phase: str
    state_version: int
    disposition: str
    reason_code: str
    input_tokens: int = 0
    output_tokens: int = 0


class ActivationScheduler:
    def __init__(
        self,
        repository: CanonicalRepository,
        gateway: GatewayService | None,
        checkpoints: BoundaryCheckpointStore,
        *,
        owner: str = "activation-scheduler-1",
        program: BoundedActivationProgram | None = None,
        retryable_error: Callable[[Exception], bool] | None = None,
    ) -> None:
        if gateway is None and program is None:
            raise ValueError("ActivationScheduler requires a Gateway or Deep Agent program")
        self._repository = repository
        self._gateway = gateway
        self._checkpoints = checkpoints
        self._owner = owner
        self._program = program
        self._retryable_error = retryable_error or (lambda _error: False)

    def run_next_activation(self, *, case_id: UUID | None = None) -> UUID | None:
        result = self.run_next_activation_with_result(case_id=case_id)
        return result.activation_id if result is not None else None

    def run_next_activation_with_result(
        self, *, case_id: UUID | None = None
    ) -> ActivationExecution | None:
        activation = self._repository.claim_next_wakeup(self._owner, case_id=case_id)
        if activation is None:
            return None
        activation_id = UUID(str(activation["activation_id"]))
        claimed_case_id = UUID(str(activation["case_id"]))
        case = dict(self._repository.case_snapshot(claimed_case_id))
        input_phase = str(case["sop_phase"])
        input_state_version = int(case["state_version"])
        disposition = "COMPLETED"
        reason_code = "ACTIVATION_COMPLETED"
        input_tokens = 0
        output_tokens = 0
        working_summary: Mapping[str, Any] | None = None
        if case["lifecycle_status"] == "TERMINAL":
            self._repository.finish_terminal_recovery(activation_id)
            disposition = "TERMINAL"
            reason_code = "TERMINAL_RECOVERY"
        elif self._program is not None:
            if case["sop_phase"] == SopPhase.BOOTSTRAP.value:
                case = dict(self._repository.begin_planning(activation_id))
                input_phase = str(case["sop_phase"])
                input_state_version = int(case["state_version"])
            if case["sop_phase"] not in {
                SopPhase.ADAPTING.value,
                SopPhase.PLANNING.value,
                SopPhase.REVIEWING.value,
                SopPhase.CONCLUDING.value,
            }:
                raise RuntimeError(f"model activation is forbidden in phase: {case['sop_phase']}")
            try:
                result = self._program.run(activation=activation, case=case)
            except Exception as error:
                if not self._retryable_error(error):
                    self._repository.fail_activation(
                        activation_id, error_code=type(error).__name__
                    )
                    raise
                self._repository.yield_activation_for_retry(
                    activation_id, error_code=type(error).__name__
                )
                disposition = "YIELDED"
                reason_code = f"RETRY:{type(error).__name__}"
            else:
                if result.final.activation_id != activation_id:
                    raise RuntimeError("ActivationFinal belongs to another activation")
                disposition = result.final.disposition.value
                reason_code = result.final.reason_code
                input_tokens = result.input_tokens
                output_tokens = result.output_tokens
                working_summary = result.final.working_summary.model_dump(mode="python")
                self._repository.record_activation_usage(
                    activation_id,
                    input_tokens=input_tokens,
                    output_tokens=output_tokens,
                    wall_time_ms=result.wall_time_ms,
                )
        elif case["sop_phase"] == SopPhase.BOOTSTRAP.value:
            assert self._gateway is not None
            self._gateway.plan_initial_query(activation_id, claimed_case_id)
        elif case["sop_phase"] == SopPhase.REVIEWING.value:
            assert self._gateway is not None
            self._gateway.review_commit_and_conclude(activation_id, claimed_case_id)
        else:
            raise RuntimeError(f"unsupported T-002 phase: {case['sop_phase']}")
        current = dict(self._repository.case_snapshot(claimed_case_id))
        self._checkpoints.save(
            case=current,
            activation_id=activation_id,
            working_summary=working_summary,
        )
        return ActivationExecution(
            activation_id=activation_id,
            case_id=claimed_case_id,
            input_phase=input_phase,
            input_state_version=input_state_version,
            output_phase=str(current["sop_phase"]),
            state_version=int(current["state_version"]),
            disposition=disposition,
            reason_code=reason_code,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
        )

    def enqueue_recovery(self, case_id: UUID) -> None:
        self._repository.enqueue_recovery(case_id)

    def enqueue_duplicate(self, event: dict[str, Any]) -> None:
        self._repository.enqueue_duplicate(event)
