"""Write or verify deterministic JSON Schema snapshots."""

import argparse
import json
from pathlib import Path
from typing import Final

from pydantic import BaseModel

from invst.contracts.autonomy import (
    CaseEvent,
    EvaluationRun,
    EvaluationValidity,
    FrozenProviderQueryPlan,
    IntentCompilationResult,
    InvestigationIntent,
    ProviderAlertDescriptor,
    ProviderBaselineVersion,
)
from invst.contracts.compiler import (
    CompiledQueryPlan,
    IntentCompilerRequest,
    IntentRefinementFeedback,
)
from invst.contracts.governance import (
    CandidateWorkingCopyRef,
    HumanWaitInterrupt,
    ReviewSessionRef,
    SubmitReviewDecisionsRequest,
    SubmitReviewDecisionsResult,
)
from invst.contracts.persistence import (
    AgentActivation,
    AgentDispatch,
    CaseState,
    InvestigationTreeDocument,
    QueryActionStateSnapshot,
    QueryAttemptStateSnapshot,
    RoundStateSnapshot,
    SopDecision,
    WakeupEvent,
)
from invst.contracts.projection import CanonicalGraphSnapshot, EvidenceSubgraphResult
from invst.contracts.raw import RawFragmentHandle, RawFragmentRequest, RawReadPrincipal
from invst.contracts.settings import Settings
from invst.contracts.skills import (
    ActivationFinal,
    CapabilityAdaptationOutput,
    CaseConclusionOutput,
    EvidenceReviewOutput,
    FrontierPlanningOutput,
    PhaseInvocationContext,
    RuntimeTaskEnvelope,
)
from invst.contracts.tools import (
    AlertTracingReport,
    GatewayResponse,
    RequestMetadata,
    StartAlertTracingRequest,
    StartAlertTracingResult,
    TaskListResult,
    TaskStatus,
)

REPOSITORY_ROOT: Final = Path(__file__).resolve().parents[3]
SNAPSHOT_DIRECTORY: Final = REPOSITORY_ROOT / "schemas" / "contracts"

SCHEMA_MODELS: Final[dict[str, type[BaseModel]]] = {
    "activation-final.v1": ActivationFinal,
    "alert-tracing-report.v1": AlertTracingReport,
    "alert-tracing-task-list.v1": TaskListResult,
    "alert-tracing-task-status.v1": TaskStatus,
    "agent-activation.v1": AgentActivation,
    "agent-dispatch.v1": AgentDispatch,
    "capability-adaptation-output.v1": CapabilityAdaptationOutput,
    "candidate-working-copy-ref.v1": CandidateWorkingCopyRef,
    "case-event.v1": CaseEvent,
    "case-conclusion-output.v1": CaseConclusionOutput,
    "case-state.v1": CaseState,
    "canonical-graph-snapshot.v1": CanonicalGraphSnapshot,
    "compiled-query-plan.v1": CompiledQueryPlan,
    "evidence-review-output.v1": EvidenceReviewOutput,
    "evidence-subgraph-result.v1": EvidenceSubgraphResult,
    "evaluation-run.v1": EvaluationRun,
    "evaluation-validity.v1": EvaluationValidity,
    "frozen-provider-query-plan.v1": FrozenProviderQueryPlan,
    "frontier-planning-output.v1": FrontierPlanningOutput,
    "gateway-response.v1": GatewayResponse,
    "human-wait-interrupt.v1": HumanWaitInterrupt,
    "intent-compiler-request.v1": IntentCompilerRequest,
    "intent-compilation-result.v1": IntentCompilationResult,
    "intent-refinement-feedback.v1": IntentRefinementFeedback,
    "investigation-intent.v1": InvestigationIntent,
    "investigation-tree.v1": InvestigationTreeDocument,
    "phase-invocation.v1": PhaseInvocationContext,
    "provider-alert-descriptor.v1": ProviderAlertDescriptor,
    "provider-baseline-version.v1": ProviderBaselineVersion,
    "query-action-state.v1": QueryActionStateSnapshot,
    "query-attempt-state.v1": QueryAttemptStateSnapshot,
    "raw-fragment-handle.v1": RawFragmentHandle,
    "raw-fragment-request.v1": RawFragmentRequest,
    "raw-read-principal.v1": RawReadPrincipal,
    "request-metadata.v1": RequestMetadata,
    "review-session-ref.v1": ReviewSessionRef,
    "round-state.v1": RoundStateSnapshot,
    "runtime-task-envelope.v1": RuntimeTaskEnvelope,
    "settings.v1": Settings,
    "sop-decision.v1": SopDecision,
    "start-alert-tracing-request.v1": StartAlertTracingRequest,
    "start-alert-tracing-result.v1": StartAlertTracingResult,
    "submit-review-decisions-request.v1": SubmitReviewDecisionsRequest,
    "submit-review-decisions-result.v1": SubmitReviewDecisionsResult,
    "wakeup-event.v1": WakeupEvent,
}


def rendered_schema(model: type[BaseModel]) -> str:
    return (
        json.dumps(model.model_json_schema(), ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    )


def write_snapshots() -> None:
    SNAPSHOT_DIRECTORY.mkdir(parents=True, exist_ok=True)
    for name, model in SCHEMA_MODELS.items():
        (SNAPSHOT_DIRECTORY / f"{name}.json").write_text(rendered_schema(model), encoding="utf-8")


def check_snapshots() -> list[str]:
    failures: list[str] = []
    expected_names = {f"{name}.json" for name in SCHEMA_MODELS}
    actual_names = {path.name for path in SNAPSHOT_DIRECTORY.glob("*.json")}
    for unexpected in sorted(actual_names - expected_names):
        failures.append(f"unexpected snapshot: {unexpected}")
    for name, model in SCHEMA_MODELS.items():
        path = SNAPSHOT_DIRECTORY / f"{name}.json"
        if not path.exists():
            failures.append(f"missing snapshot: {path.name}")
        elif path.read_text(encoding="utf-8") != rendered_schema(model):
            failures.append(f"stale snapshot: {path.name}")
    return failures


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--write", action="store_true", help="replace snapshots")
    mode.add_argument("--check", action="store_true", help="fail on missing or stale snapshots")
    arguments = parser.parse_args()
    if arguments.write:
        write_snapshots()
        return 0
    failures = check_snapshots()
    if failures:
        parser.exit(1, "\n".join(failures) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
