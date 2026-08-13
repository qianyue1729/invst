"""Canonical persistence port used by the T-002 vertical slice."""

from collections.abc import Mapping, Sequence
from typing import Any, Protocol
from uuid import UUID

from invst.contracts.tools import (
    AlertTracingReport,
    StartAlertTracingRequest,
    StartAlertTracingResult,
    TaskListResult,
    TaskStatus,
)


class CanonicalRepository(Protocol):
    def bootstrap_approved_case(
        self,
        *,
        deployment_id: UUID,
        main_thread_id: str,
        request: StartAlertTracingRequest,
    ) -> StartAlertTracingResult: ...

    def task_status(self, task_id: UUID) -> TaskStatus: ...

    def task_status_for_case(self, case_id: UUID) -> TaskStatus: ...

    def list_tasks(self) -> TaskListResult: ...

    def report(self, task_id: UUID) -> AlertTracingReport | None: ...

    def claim_next_wakeup(
        self, owner: str, *, case_id: UUID | None = None
    ) -> Mapping[str, Any] | None: ...

    def plan_query(
        self,
        activation_id: UUID,
        query_plan: Mapping[str, Any],
        *,
        expected_state_version: int | None = None,
        planning_output: Mapping[str, Any] | None = None,
        model_invocation_id: UUID | None = None,
        budget_limits: Mapping[str, int] | None = None,
    ) -> Mapping[str, Any]: ...

    def claim_next_action(
        self, owner: str, *, case_id: UUID | None = None
    ) -> Mapping[str, Any] | None: ...

    def complete_action(
        self,
        *,
        attempt_id: UUID,
        object_metadata: Mapping[str, Any],
        record_index: Sequence[Mapping[str, Any]],
        actual_usage: Mapping[str, int] | None = None,
    ) -> Mapping[str, Any]: ...

    def fail_action(self, *, attempt_id: UUID, error_code: str) -> None: ...

    def receipt_for_case(self, case_id: UUID) -> Mapping[str, Any]: ...

    def receipts_for_case(self, case_id: UUID) -> Sequence[Mapping[str, Any]]: ...

    def record_raw_evidence_access(
        self,
        *,
        deployment_id: UUID,
        case_id: UUID,
        receipt_id: UUID,
        actor_id: str,
        purpose: str,
        record_selectors: Sequence[str],
        field_paths: Sequence[str],
        result: str,
    ) -> None: ...

    def committed_round_count(self, case_id: UUID) -> int: ...

    def begin_planning(self, activation_id: UUID) -> Mapping[str, Any]: ...

    def request_conclusion(
        self,
        activation_id: UUID,
        *,
        expected_state_version: int,
        minimum_rounds: int,
    ) -> Mapping[str, Any]: ...

    def yield_activation_for_retry(
        self, activation_id: UUID, *, error_code: str
    ) -> Mapping[str, Any]: ...

    def fail_activation(self, activation_id: UUID, *, error_code: str) -> None: ...

    def record_activation_usage(
        self,
        activation_id: UUID,
        *,
        input_tokens: int,
        output_tokens: int,
        wall_time_ms: int = 0,
    ) -> None: ...

    def record_model_invocation(self, invocation: Mapping[str, Any]) -> None: ...

    def commit_round(
        self,
        *,
        activation_id: UUID,
        graph: Mapping[str, Sequence[Mapping[str, Any]]],
        continue_investigation: bool = False,
        expected_state_version: int | None = None,
        planning_output: Mapping[str, Any] | None = None,
        evidence_review_output: Mapping[str, Any] | None = None,
        model_invocation_id: UUID | None = None,
    ) -> UUID: ...

    def enact_success(
        self,
        *,
        activation_id: UUID,
        report: AlertTracingReport,
        proof: Mapping[str, Any],
        conclusion_candidate: Mapping[str, Any] | None = None,
        model_invocation_id: UUID | None = None,
    ) -> tuple[Mapping[str, Any], bool]: ...

    def confirm_escalation(self, effect_id: UUID, provider_ref: str) -> None: ...

    def finish_terminal_recovery(self, activation_id: UUID) -> None: ...

    def enqueue_recovery(self, case_id: UUID) -> Mapping[str, Any]: ...

    def enqueue_duplicate(self, event: Mapping[str, Any]) -> Mapping[str, Any]: ...

    def case_snapshot(self, case_id: UUID) -> Mapping[str, Any]: ...

    def put_candidate_working_copy(
        self,
        *,
        deployment_id: UUID,
        data_source_instance_id: UUID,
        capability_snapshot_id: UUID,
        expected_base_digest: str | None,
        adapter: Mapping[str, Any],
        strategy: Mapping[str, Any],
        combination: Mapping[str, Any],
        content_digest: str,
        invocation_id: UUID,
    ) -> Mapping[str, Any]: ...

    def prepare_review(
        self,
        *,
        case_id: UUID,
        proof_id: UUID,
        candidate_id: UUID,
        candidate_digest: str,
        display_refs: Mapping[str, Any],
        effect_key: str,
    ) -> Mapping[str, Any]: ...

    def submit_review_decisions(self, request: Mapping[str, Any]) -> Mapping[str, Any]: ...

    def revoke_asset_version(
        self, asset_bundle_version_id: UUID, *, actor_id: str, reason: str, effect_key: str
    ) -> None: ...

    def load_approved_asset(self, deployment_id: UUID) -> Mapping[str, Any] | None: ...

    def claim_projection(self, owner: str) -> Mapping[str, Any] | None: ...

    def canonical_graph_at_commit(self, case_id: UUID, commit_id: UUID) -> Mapping[str, Any]: ...

    def investigation_tree_at_commit(
        self, case_id: UUID, commit_id: UUID
    ) -> Mapping[str, Any]: ...

    def complete_projection(self, outbox_id: UUID) -> None: ...

    def projection_watermark(self, case_id: UUID) -> int: ...

    def list_case_commits(self, case_id: UUID) -> Sequence[UUID]: ...
