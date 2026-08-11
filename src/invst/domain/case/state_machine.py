"""Pure canonical phase policy."""

from dataclasses import dataclass

from invst.contracts.enums import AllowedAction, LifecycleStatus, SopPhase

ALLOWED_ACTIONS_BY_PHASE: dict[SopPhase, frozenset[AllowedAction]] = {
    SopPhase.BOOTSTRAP: frozenset(),
    SopPhase.ADAPTING: frozenset(
        {
            AllowedAction.READ_CAPABILITY_SCHEMA,
            AllowedAction.COMPARE_CAPABILITY_SCHEMA,
            AllowedAction.READ_ASSET_SEMANTICS,
            AllowedAction.SUBMIT_ADAPTATION_CANDIDATE,
        }
    ),
    SopPhase.PLANNING: frozenset(
        {
            AllowedAction.READ_CASE_SNAPSHOT,
            AllowedAction.READ_EVIDENCE_SUBGRAPH,
            AllowedAction.SUBMIT_INVESTIGATION_INTENTS,
            AllowedAction.REQUEST_CONCLUSION,
        }
    ),
    SopPhase.QUERYING: frozenset(),
    SopPhase.REVIEWING: frozenset(
        {
            AllowedAction.READ_RAW_FRAGMENT,
            AllowedAction.READ_ASSET_SEMANTICS,
            AllowedAction.SUBMIT_EVIDENCE_REVIEW,
        }
    ),
    SopPhase.CONCLUDING: frozenset(
        {
            AllowedAction.READ_CASE_SNAPSHOT,
            AllowedAction.READ_EVIDENCE_SUBGRAPH,
            AllowedAction.SUBMIT_CONCLUSION_CANDIDATE,
        }
    ),
    SopPhase.VERIFYING: frozenset(),
    SopPhase.TERMINAL: frozenset(),
}


@dataclass(frozen=True, slots=True)
class CanonicalPhaseView:
    lifecycle: LifecycleStatus
    phase: SopPhase
    state_version: int

    @property
    def allowed_actions(self) -> frozenset[AllowedAction]:
        if self.lifecycle is LifecycleStatus.TERMINAL:
            return frozenset()
        return ALLOWED_ACTIONS_BY_PHASE[self.phase]
