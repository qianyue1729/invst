"""Adapt canonical repository state to the Agent middleware contract."""

from collections.abc import Mapping
from uuid import UUID

from invst.app.alert_tracing_agent.runtime import CanonicalAgentState
from invst.application.ports import CanonicalRepository
from invst.contracts.enums import SopPhase
from invst.contracts.tools import GATEWAY_TOOLS_BY_PHASE


class RepositoryStateProvider:
    def __init__(
        self,
        repository: CanonicalRepository,
        *,
        activation_id: UUID,
        excluded_tools_by_phase: Mapping[SopPhase, frozenset[str]] | None = None,
    ) -> None:
        self._repository = repository
        self._activation_id = activation_id
        self._excluded_tools_by_phase = dict(excluded_tools_by_phase or {})

    def load(self, case_id: UUID) -> CanonicalAgentState:
        case = self._repository.case_snapshot(case_id)
        phase = SopPhase(case["sop_phase"])
        return CanonicalAgentState(
            case_id=case_id,
            activation_id=self._activation_id,
            phase=phase,
            state_version=case["state_version"],
            commit_id=case["current_commit_id"],
            allowed_tool_names=(
                frozenset(name.value for name in GATEWAY_TOOLS_BY_PHASE[phase])
                - self._excluded_tools_by_phase.get(phase, frozenset())
            ),
        )
