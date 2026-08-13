"""Thread-safe canonical repository fake with PostgreSQL table semantics.

This adapter exists only for deterministic tests. The production adapter uses the
same application port and SQL migration; no model or Agent can access either one.
"""

import json
from collections import defaultdict
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from copy import deepcopy
from datetime import UTC, datetime, timedelta
from threading import RLock
from typing import Any
from uuid import UUID

from invst.application.ids import canonical_digest, new_uuid7
from invst.application.investigation_tree import (
    commit_investigation_tree,
    initial_investigation_tree,
)
from invst.contracts.enums import ErrorScope, ExternalActionStatus
from invst.contracts.tools import (
    AlertTracingReport,
    StartAlertTracingRequest,
    StartAlertTracingResult,
    TaskListResult,
    TaskStatus,
)
from invst.domain.failure import DomainFailure

Row = dict[str, Any]


class MemoryCanonicalRepository:
    """Closed, transactional test double; raw content is deliberately absent."""

    def __init__(self, *, lease_seconds: int = 60) -> None:
        self._tables: defaultdict[str, dict[UUID, Row]] = defaultdict(dict)
        self._lock = RLock()
        self._lease_seconds = lease_seconds

    @contextmanager
    def _atomic(self) -> Iterator[None]:
        with self._lock:
            before = deepcopy(self._tables)
            try:
                yield
            except Exception:
                self._tables = before
                raise

    def seed(self, table: str, row_id: UUID, row: Mapping[str, Any]) -> None:
        with self._lock:
            self._tables[table][row_id] = dict(row)

    def seed_approved_fixture(self, fixture: Any) -> None:
        self.seed(
            "invst_core.deployment",
            fixture.deployment_id,
            {
                "deployment_id": fixture.deployment_id,
                "logical_tenant_key": "test-deployment",
                "status": "ACTIVE",
                "kek_ref": "fake-kms/deployment-key",
            },
        )
        self.seed(
            "invst_asset.data_source_instance",
            fixture.data_source_instance_id,
            {
                "data_source_instance_id": fixture.data_source_instance_id,
                "deployment_id": fixture.deployment_id,
                "capability_snapshot_id": fixture.capability_snapshot_id,
                "mcp_identity": "fake-security-events",
                "mcp_version": "1",
                "connection_profile_ref": "secret://fake-readonly",
                "permission_fingerprint": "e" * 64,
                "status": "ACTIVE",
            },
        )
        self.seed(
            "invst_asset.approved_asset_bundle_version",
            fixture.asset_bundle_version_id,
            {
                "asset_bundle_version_id": fixture.asset_bundle_version_id,
                "deployment_id": fixture.deployment_id,
                "version": f"asset:{fixture.strategy_version_ref}",
                "strategy_version_ref": fixture.strategy_version_ref,
                "content_digest": canonical_digest(
                    f"approved-asset:{fixture.strategy_version_ref}"
                ),
                "status": "APPROVED",
            },
        )
        self.seed(
            "invst_agent.autonomy_policy_version",
            fixture.autonomy_policy_version_id,
            {
                "autonomy_policy_version_id": fixture.autonomy_policy_version_id,
                "deployment_id": fixture.deployment_id,
                "version": "autonomy-v1",
                "content_digest": canonical_digest("autonomy-v1"),
                "status": "ACTIVE",
            },
        )

    def count(self, table: str) -> int:
        with self._lock:
            return len(self._tables[table])

    def rows(self, table: str) -> list[Row]:
        with self._lock:
            return deepcopy(list(self._tables[table].values()))

    def _dispatch_for_case(self, case_id: UUID) -> Row:
        return next(
            row
            for row in self._tables["invst_agent.agent_dispatch"].values()
            if row["case_id"] == case_id
        )

    def _case_for_task(self, task_id: UUID) -> tuple[Row, Row]:
        try:
            dispatch = next(
                row
                for row in self._tables["invst_agent.agent_dispatch"].values()
                if row["task_id"] == task_id
            )
        except StopIteration as error:
            raise DomainFailure(
                ErrorScope.ACTION_LOCAL,
                "TASK_NOT_FOUND",
                "Alert tracing task does not exist",
            ) from error
        return dispatch, self._tables["invst_core.case_record"][dispatch["case_id"]]

    def bootstrap_approved_case(
        self,
        *,
        deployment_id: UUID,
        main_thread_id: str,
        request: StartAlertTracingRequest,
    ) -> StartAlertTracingResult:
        request_digest = canonical_digest(request.model_dump(mode="json"))
        with self._atomic():
            for case in self._tables["invst_core.case_record"].values():
                if (
                    case["deployment_id"] == deployment_id
                    and case["alert_source_instance_id"] == request.alert_source_instance_id
                    and case["alert_external_ref"] == request.alert_external_ref
                ):
                    dispatch = self._dispatch_for_case(case["case_id"])
                    if dispatch["request_digest"] != request_digest:
                        raise DomainFailure(
                            ErrorScope.ACTION_LOCAL,
                            "IDEMPOTENCY_MISMATCH",
                            "Alert already exists with different start inputs",
                        )
                    return StartAlertTracingResult(
                        task_id=dispatch["task_id"],
                        case_id=case["case_id"],
                        status=dispatch["runtime_status"],
                    )

            data_source = self._tables["invst_asset.data_source_instance"].get(
                request.alert_source_instance_id
            )
            if data_source is None or data_source["deployment_id"] != deployment_id:
                raise DomainFailure(
                    ErrorScope.CASE_SCOPED,
                    "DISPATCH_DENIED",
                    "Data source is outside the deployment scope",
                )
            asset = next(
                (
                    row
                    for row in self._tables["invst_asset.approved_asset_bundle_version"].values()
                    if row["deployment_id"] == deployment_id and row["status"] == "APPROVED"
                ),
                None,
            )
            policies = [
                row
                for row in self._tables["invst_agent.autonomy_policy_version"].values()
                if row["deployment_id"] == deployment_id and row["status"] == "ACTIVE"
            ]
            policy = (
                max(policies, key=lambda row: str(row.get("created_at", ""))) if policies else None
            )
            if policy is None:
                raise DomainFailure(
                    ErrorScope.CASE_SCOPED,
                    "AUTONOMY_POLICY_MISSING",
                    "Autonomy policy is unavailable",
                )
            candidate: Row | None = None
            if asset is None:
                candidate = next(
                    (
                        row
                        for row in self._tables["invst_asset.candidate_working_copy"].values()
                        if row["deployment_id"] == deployment_id
                        and row["data_source_instance_id"] == request.alert_source_instance_id
                        and row["status"] == "ACTIVE"
                    ),
                    None,
                )
                if candidate is None:
                    candidate_id = new_uuid7()
                    empty_adapter: dict[str, Any] = {}
                    empty_strategy: dict[str, Any] = {}
                    empty_combination: dict[str, Any] = {
                        "capability_snapshot_ref": str(data_source["capability_snapshot_id"])
                    }
                    candidate = {
                        "candidate_id": candidate_id,
                        "deployment_id": deployment_id,
                        "data_source_instance_id": request.alert_source_instance_id,
                        "capability_snapshot_id": data_source["capability_snapshot_id"],
                        "adapter_json": empty_adapter,
                        "strategy_json": empty_strategy,
                        "combination_json": empty_combination,
                        "content_digest": canonical_digest(
                            {
                                "adapter": empty_adapter,
                                "strategy": empty_strategy,
                                "combination": empty_combination,
                            }
                        ),
                        "updated_at": datetime.now(UTC),
                        "updated_by_invocation_id": new_uuid7(),
                        "status": "ACTIVE",
                    }
                    self._tables["invst_asset.candidate_working_copy"][candidate_id] = candidate

            now = datetime.now(UTC)
            case_id = new_uuid7()
            dispatch_id = new_uuid7()
            task_id = new_uuid7()
            subagent_thread_id = new_uuid7()
            commit_id = new_uuid7()
            event_id = new_uuid7()
            tree_document = initial_investigation_tree(case_id, request).model_dump(mode="json")
            case: Row = {
                "case_id": case_id,
                "deployment_id": deployment_id,
                "alert_external_ref": request.alert_external_ref,
                "alert_source_instance_id": request.alert_source_instance_id,
                "asset_mode": "APPROVED" if asset is not None else "CANDIDATE",
                "asset_bundle_version_id": (
                    asset["asset_bundle_version_id"] if asset is not None else None
                ),
                "candidate_id": candidate["candidate_id"] if candidate is not None else None,
                "initial_capability_snapshot_id": data_source["capability_snapshot_id"],
                "autonomy_policy_version_id": policy["autonomy_policy_version_id"],
                "allowed_time_start": request.allowed_time_start,
                "allowed_time_end": request.allowed_time_end,
                "lifecycle_status": "CREATED",
                "sop_phase": "BOOTSTRAP" if asset is not None else "ADAPTING",
                "investigation_result": None,
                "state_version": 0,
                "waiting_reason": None,
                "waiting_ref": None,
                "external_action_status": "NOT_REQUIRED",
                "current_commit_id": commit_id,
                "current_commit_seq": 0,
                "created_at": now,
                "terminal_at": None,
            }
            dispatch: Row = {
                "dispatch_id": dispatch_id,
                "deployment_id": deployment_id,
                "case_id": case_id,
                "task_id": task_id,
                "main_thread_id": main_thread_id,
                "subagent_thread_id": subagent_thread_id,
                "subagent_graph_id": "alert-tracing-v1",
                "start_effect_key": canonical_digest(
                    [deployment_id, request.alert_source_instance_id, request.alert_external_ref]
                ),
                "request_digest": request_digest,
                "runtime_status": "QUEUED",
                "created_at": now,
                "last_wakeup_at": None,
                "terminal_at": None,
            }
            self._tables["invst_core.case_record"][case_id] = case
            self._tables["invst_agent.agent_dispatch"][dispatch_id] = dispatch
            self._tables["invst_core.case_commit"][commit_id] = {
                "commit_id": commit_id,
                "case_id": case_id,
                "commit_seq": 0,
                "parent_commit_id": None,
                "round_id": None,
                "tree_version": 0,
                "graph_version": 0,
                "change_set_digest": canonical_digest(tree_document),
                "action_set_digest": canonical_digest([]),
                "effect_key": f"bootstrap:{case_id}",
                "committed_at": now,
            }
            self._tables["invst_core.investigation_tree_version"][commit_id] = {
                "case_id": case_id,
                "tree_version": 0,
                "commit_id": commit_id,
                "commit_seq": 0,
                "tree_document": tree_document,
                "document_digest": canonical_digest(tree_document),
            }
            self._tables["invst_core.evidence_graph_version"][commit_id] = {
                "case_id": case_id,
                "graph_version": 0,
                "commit_id": commit_id,
                "commit_seq": 0,
                "entity_count": 0,
                "relation_count": 0,
                "fact_count": 0,
                "digest": canonical_digest([]),
            }
            self._tables["invst_core.external_claim"][new_uuid7()] = {
                "case_id": case_id,
                "claim_type": "ALERT",
                "source_ref": request.alert_external_ref,
                "first_commit_id": commit_id,
            }
            self._insert_wakeup(
                event_id=event_id,
                case_id=case_id,
                dispatch_id=dispatch_id,
                kind="CASE_STARTED",
                source_ref=request.alert_external_ref,
                source_state_version=0,
                dedupe_key=f"{case_id}:CASE_STARTED:0",
            )
            return StartAlertTracingResult(task_id=task_id, case_id=case_id, status="QUEUED")

    def task_status(self, task_id: UUID) -> TaskStatus:
        with self._lock:
            dispatch, case = self._case_for_task(task_id)
            return TaskStatus(
                task_id=task_id,
                case_id=case["case_id"],
                runtime_status=dispatch["runtime_status"],
                lifecycle_status=case["lifecycle_status"],
                phase=case["sop_phase"],
                investigation_result=case["investigation_result"],
                external_action_status=case["external_action_status"],
                state_version=case["state_version"],
                waiting_reason=case["waiting_reason"],
                progress_summary=f"phase={case['sop_phase']}; commit={case['current_commit_seq']}",
                report_available=case["case_id"] in self._tables["invst_core.case_report"],
            )

    def task_status_for_case(self, case_id: UUID) -> TaskStatus:
        with self._lock:
            return self.task_status(self._dispatch_for_case(case_id)["task_id"])

    def list_tasks(self) -> TaskListResult:
        with self._lock:
            items = [
                self.task_status(row["task_id"])
                for row in sorted(
                    self._tables["invst_agent.agent_dispatch"].values(),
                    key=lambda item: item["created_at"],
                )
            ]
            return TaskListResult(items=items)

    def report(self, task_id: UUID) -> AlertTracingReport | None:
        with self._lock:
            _, case = self._case_for_task(task_id)
            row = self._tables["invst_core.case_report"].get(case["case_id"])
            return AlertTracingReport.model_validate(row) if row else None

    def _insert_wakeup(
        self,
        *,
        event_id: UUID,
        case_id: UUID,
        dispatch_id: UUID,
        kind: str,
        source_ref: str,
        source_state_version: int,
        dedupe_key: str,
    ) -> Row:
        existing = next(
            (
                row
                for row in self._tables["invst_agent.wakeup_event"].values()
                if row["dedupe_key"] == dedupe_key
            ),
            None,
        )
        if existing is not None:
            return existing
        row: Row = {
            "event_id": event_id,
            "case_id": case_id,
            "dispatch_id": dispatch_id,
            "kind": kind,
            "source_ref": source_ref,
            "source_state_version": source_state_version,
            "dedupe_key": dedupe_key,
            "state": "PENDING",
            "attempts": 0,
            "max_attempts": 5,
            "created_at": datetime.now(UTC),
            "consumed_at": None,
        }
        self._tables["invst_agent.wakeup_event"][event_id] = row
        return row

    def claim_next_wakeup(self, owner: str, *, case_id: UUID | None = None) -> Row | None:
        with self._atomic():
            pending = sorted(
                (
                    row
                    for row in self._tables["invst_agent.wakeup_event"].values()
                    if row["state"] == "PENDING" and (case_id is None or row["case_id"] == case_id)
                ),
                key=lambda item: item["created_at"],
            )
            for event in pending:
                if self.active_activation_count(event["case_id"]):
                    continue
                case = self._tables["invst_core.case_record"][event["case_id"]]
                dispatch = self._tables["invst_agent.agent_dispatch"][event["dispatch_id"]]
                activation_id = new_uuid7()
                now = datetime.now(UTC)
                activation = {
                    "activation_id": activation_id,
                    "dispatch_id": dispatch["dispatch_id"],
                    "case_id": case["case_id"],
                    "subagent_thread_id": dispatch["subagent_thread_id"],
                    "task_id": dispatch["task_id"],
                    "trigger_event_id": event["event_id"],
                    "input_state_version": case["state_version"],
                    "output_state_version": None,
                    "input_phase": case["sop_phase"],
                    "output_phase": None,
                    "state": "RUNNING",
                    "lease_owner": owner,
                    "lease_token": str(new_uuid7()),
                    "lease_expires_at": now + timedelta(seconds=180),
                    "budget_json": {"model_steps": 12, "tool_calls": 16},
                    "usage_json": {},
                    "yield_reason": None,
                    "started_at": now,
                    "ended_at": None,
                }
                self._tables["invst_agent.agent_activation"][activation_id] = activation
                event["state"] = "CONSUMED"
                event["attempts"] += 1
                event["consumed_at"] = now
                dispatch["runtime_status"] = "RUNNING"
                dispatch["last_wakeup_at"] = now
                return deepcopy(activation)
            return None

    def active_activation_count(self, case_id: UUID) -> int:
        with self._lock:
            return sum(
                row["case_id"] == case_id and row["state"] in {"LEASED", "RUNNING"}
                for row in self._tables["invst_agent.agent_activation"].values()
            )

    def begin_planning(self, activation_id: UUID) -> Row:
        with self._atomic():
            activation = self._tables["invst_agent.agent_activation"][activation_id]
            case = self._tables["invst_core.case_record"][activation["case_id"]]
            if case["sop_phase"] == "PLANNING":
                return deepcopy(case)
            if case["sop_phase"] != "BOOTSTRAP":
                raise DomainFailure(
                    ErrorScope.ACTION_LOCAL,
                    "BOOTSTRAP_PHASE_MISMATCH",
                    "Approved demo case can enter planning only from BOOTSTRAP",
                )
            case["lifecycle_status"] = "RUNNING"
            case["sop_phase"] = "PLANNING"
            case["state_version"] += 1
            return deepcopy(case)

    def committed_round_count(self, case_id: UUID) -> int:
        with self._lock:
            return sum(
                row["case_id"] == case_id and row["state"] == "COMMITTED"
                for row in self._tables["invst_core.round_record"].values()
            )

    def yield_activation_for_retry(self, activation_id: UUID, *, error_code: str) -> Row:
        with self._atomic():
            activation = self._tables["invst_agent.agent_activation"][activation_id]
            case = self._tables["invst_core.case_record"][activation["case_id"]]
            if activation["state"] not in {"RUNNING", "LEASED"}:
                return deepcopy(activation)
            self._finish_activation(
                activation,
                "YIELDED",
                "MODEL_STOPPED",
                case,
            )
            activation["error_scope"] = "ATTEMPT_LOCAL"
            activation["error_code"] = error_code
            dispatch = self._dispatch_for_case(case["case_id"])
            dispatch["runtime_status"] = "WAITING"
            event = self._insert_wakeup(
                event_id=new_uuid7(),
                case_id=case["case_id"],
                dispatch_id=dispatch["dispatch_id"],
                kind="RETRY",
                source_ref=str(activation_id),
                source_state_version=case["state_version"],
                dedupe_key=f"{case['case_id']}:MODEL_RETRY:{activation_id}",
            )
            return deepcopy(event)

    def fail_activation(self, activation_id: UUID, *, error_code: str) -> None:
        with self._atomic():
            activation = self._tables["invst_agent.agent_activation"][activation_id]
            if activation["state"] not in {"RUNNING", "LEASED"}:
                return
            case = self._tables["invst_core.case_record"][activation["case_id"]]
            case["lifecycle_status"] = "TERMINAL"
            case["sop_phase"] = "TERMINAL"
            case["investigation_result"] = "BLOCKED"
            case["block_scope"] = "CASE_SCOPED"
            case["terminal_reason_code"] = error_code
            case["terminal_at"] = datetime.now(UTC)
            case["state_version"] += 1
            self._finish_activation(activation, "FAILED", None, case)
            activation["error_scope"] = "CASE_SCOPED"
            activation["error_code"] = error_code
            activation["usage_json"] = {
                "input_tokens": 0,
                "output_tokens": 0,
                "total_tokens": 0,
                "wall_time_ms": 0,
            }
            dispatch = self._dispatch_for_case(case["case_id"])
            dispatch["runtime_status"] = "FAILED"
            dispatch["terminal_at"] = case["terminal_at"]

    def record_activation_usage(
        self,
        activation_id: UUID,
        *,
        input_tokens: int,
        output_tokens: int,
        wall_time_ms: int = 0,
    ) -> None:
        with self._atomic():
            self._tables["invst_agent.agent_activation"][activation_id]["usage_json"] = {
                "input_tokens": input_tokens,
                "output_tokens": output_tokens,
                "total_tokens": input_tokens + output_tokens,
                "wall_time_ms": wall_time_ms,
            }

    def record_model_invocation(self, invocation: Mapping[str, Any]) -> None:
        invocation_id = UUID(str(invocation["invocation_id"]))
        with self._atomic():
            self._tables["invst_agent.model_invocation_audit"].setdefault(
                invocation_id, deepcopy(dict(invocation))
            )

    def request_conclusion(
        self,
        activation_id: UUID,
        *,
        expected_state_version: int,
        minimum_rounds: int,
    ) -> Row:
        with self._atomic():
            activation = self._tables["invst_agent.agent_activation"][activation_id]
            case = self._tables["invst_core.case_record"][activation["case_id"]]
            if case["state_version"] != expected_state_version:
                raise DomainFailure(
                    ErrorScope.ACTION_LOCAL,
                    "STALE_STATE",
                    "Canonical case version changed before conclusion request",
                )
            if case["sop_phase"] != "PLANNING":
                raise DomainFailure(
                    ErrorScope.ACTION_LOCAL,
                    "PHASE_MISMATCH",
                    "Conclusion can be requested only from PLANNING",
                )
            if self.committed_round_count(case["case_id"]) < minimum_rounds:
                raise DomainFailure(
                    ErrorScope.ACTION_LOCAL,
                    "MINIMUM_EVIDENCE_ROUNDS_NOT_MET",
                    f"At least {minimum_rounds} committed evidence rounds are required",
                )
            case["sop_phase"] = "CONCLUDING"
            case["state_version"] += 1
            effect_key = f"request-conclusion:{case['case_id']}:{case['current_commit_id']}"
            self._record_sop_decision(
                activation=activation,
                semantic_action="REQUEST_CONCLUSION",
                output_state_version=case["state_version"],
                effect_key=effect_key,
                effect_refs=[str(case["current_commit_id"])],
            )
            return deepcopy(case)

    def plan_query(
        self,
        activation_id: UUID,
        query_plan: Mapping[str, Any],
        *,
        expected_state_version: int | None = None,
        planning_output: Mapping[str, Any] | None = None,
        model_invocation_id: UUID | None = None,
        budget_limits: Mapping[str, int] | None = None,
    ) -> Row:
        del budget_limits
        with self._atomic():
            activation = self._tables["invst_agent.agent_activation"][activation_id]
            case = self._tables["invst_core.case_record"][activation["case_id"]]
            effect_key = f"plan:{case['case_id']}:{case['current_commit_id']}"
            existing = next(
                (
                    row
                    for row in self._tables["invst_query.query_action"].values()
                    if row["effect_key"] == effect_key
                ),
                None,
            )
            if existing is not None:
                return deepcopy(existing)
            expected_version = (
                activation["input_state_version"]
                if expected_state_version is None
                else expected_state_version
            )
            if case["state_version"] != expected_version:
                self._supersede_activation(activation, "STALE_STATE")
                raise DomainFailure(
                    ErrorScope.ACTION_LOCAL,
                    "STALE_STATE",
                    "Canonical case version changed",
                )
            round_id = new_uuid7()
            action_id = new_uuid7()
            action_set_digest = canonical_digest([action_id])
            round_no = 1 + max(
                (
                    int(row["round_no"])
                    for row in self._tables["invst_core.round_record"].values()
                    if row["case_id"] == case["case_id"]
                ),
                default=0,
            )
            self._tables["invst_core.round_record"][round_id] = {
                "round_id": round_id,
                "case_id": case["case_id"],
                "round_no": round_no,
                "input_commit_id": case["current_commit_id"],
                "state": "ACTIONS_PENDING",
                "action_set_digest": action_set_digest,
                "output_commit_id": None,
                "started_at": datetime.now(UTC),
                "ended_at": None,
            }
            intent_id = None
            compile_id = None
            if planning_output is not None and planning_output.get("intents"):
                intent = dict(planning_output["intents"][0])
                intent_id, compile_id = new_uuid7(), new_uuid7()
                self._tables["invst_query.investigation_intent"][intent_id] = {
                    "intent_id": intent_id,
                    "case_id": case["case_id"],
                    "round_id": round_id,
                    "client_ref": intent["client_ref"],
                    "gap_ref": UUID(str(intent["gap_ref"])),
                    "parent_intent_id": intent.get("narrowing_parent_intent_ref"),
                    "refinement_index": 0,
                    "model_invocation_id": model_invocation_id,
                    "intent_json": intent,
                    "intent_digest": canonical_digest(intent),
                    "status": "COMPILED",
                    "created_at": datetime.now(UTC),
                }
                compile_row = {
                    "compile_id": compile_id,
                    "intent_id": intent_id,
                    "attempt_index": 1,
                    "asset_version_or_candidate_digest": (
                        str(case["asset_bundle_version_id"])
                        if case["asset_mode"] == "APPROVED"
                        else str(case.get("candidate_digest"))
                    ),
                    "capability_snapshot_id": case["initial_capability_snapshot_id"],
                    "budget_view_digest": canonical_digest(query_plan.get("estimated_usage", {})),
                    "result_kind": "COMPILED",
                    "query_plan_json": dict(query_plan),
                    "feedback_json": None,
                    "result_digest": canonical_digest(query_plan),
                    "effect_key": f"compile:{intent_id}:1",
                    "created_at": datetime.now(UTC),
                }
                self._tables["invst_query.intent_compile_record"][compile_id] = compile_row
            action: Row = {
                "action_id": action_id,
                "case_id": case["case_id"],
                "round_id": round_id,
                "intent_id": intent_id,
                "compile_id": compile_id,
                "query_plan_json": dict(query_plan),
                "plan_digest": canonical_digest(query_plan),
                "effect_key": effect_key,
                "state": "READY",
                "canonical_receipt_id": None,
                "attempt_count": 0,
                "max_attempts": 3,
                "created_at": datetime.now(UTC),
            }
            self._tables["invst_query.query_action"][action_id] = action
            case["lifecycle_status"] = "WAITING_EXTERNAL"
            case["sop_phase"] = "QUERYING"
            case["state_version"] += 1
            case["waiting_reason"] = "WAITING_EXTERNAL"
            case["waiting_ref"] = str(round_id)
            self._record_sop_decision(
                activation=activation,
                semantic_action="SUBMIT_INVESTIGATION_INTENTS",
                output_state_version=case["state_version"],
                effect_key=effect_key,
                effect_refs=[str(round_id), str(action_id)],
            )
            self._finish_activation(activation, "YIELDED", "WAITING_EXTERNAL", case)
            dispatch = self._dispatch_for_case(case["case_id"])
            dispatch["runtime_status"] = "WAITING"
            return deepcopy(action)

    def claim_next_action(self, owner: str, *, case_id: UUID | None = None) -> Row | None:
        with self._atomic():
            now = datetime.now(UTC)
            action = next(
                (
                    row
                    for row in self._tables["invst_query.query_action"].values()
                    if (
                        row["state"] == "READY"
                        or (
                            row["state"] == "LEASED"
                            and row.get("lease_expires_at") is not None
                            and row["lease_expires_at"] <= now
                        )
                    )
                    and (case_id is None or row["case_id"] == case_id)
                    and row["attempt_count"] < row["max_attempts"]
                ),
                None,
            )
            if action is None:
                return None
            if action["state"] == "LEASED":
                for prior in self._tables["invst_query.query_attempt"].values():
                    if prior["action_id"] == action["action_id"] and prior["state"] == "CALLING":
                        prior["state"] = "UNKNOWN"
                        prior["call_finished_at"] = now
            action["state"] = "LEASED"
            action["lease_owner"] = owner
            action["lease_token"] = str(new_uuid7())
            action["lease_expires_at"] = now + timedelta(seconds=self._lease_seconds)
            action["attempt_count"] += 1
            attempt_id = new_uuid7()
            attempt: Row = {
                "attempt_id": attempt_id,
                "action_id": action["action_id"],
                "attempt_no": action["attempt_count"],
                "state": "CALLING",
                "actual_calls": 1,
                "actual_rows": 0,
                "actual_bytes": 0,
                "actual_cost_units": 0,
                "lease_token": action["lease_token"],
                "call_started_at": now,
                "receipt_id": None,
            }
            self._tables["invst_query.query_attempt"][attempt_id] = attempt
            return {**deepcopy(action), "attempt_id": attempt_id}

    def complete_action(
        self,
        *,
        attempt_id: UUID,
        object_metadata: Mapping[str, Any],
        record_index: Sequence[Mapping[str, Any]],
        actual_usage: Mapping[str, int] | None = None,
    ) -> Row:
        with self._atomic():
            attempt = self._tables["invst_query.query_attempt"][attempt_id]
            action = self._tables["invst_query.query_action"][attempt["action_id"]]
            receipt_id = new_uuid7()
            raw_object_id = new_uuid7()
            now = datetime.now(UTC)
            self._tables["invst_query.raw_object_metadata"][raw_object_id] = {
                "raw_object_id": raw_object_id,
                "case_id": action["case_id"],
                "attempt_id": attempt_id,
                **dict(object_metadata),
                "status": "STORED",
                "stored_at": now,
            }
            receipt: Row = {
                "receipt_id": receipt_id,
                "attempt_id": attempt_id,
                "raw_object_id": raw_object_id,
                "case_id": action["case_id"],
                "content_sha256": object_metadata["plaintext_sha256"],
                "schema_fingerprint": object_metadata["schema_fingerprint"],
                "collection_scope_json": action["query_plan_json"]["collection_scope"],
                "record_count": len(record_index),
                "byte_count": object_metadata["size_bytes"],
                "record_index": [dict(item) for item in record_index],
                "internal_object_locator": object_metadata["internal_object_locator"],
                "validation_status": "VALID",
                "created_at": now,
            }
            plan_asset = action["query_plan_json"].get("asset_ref")
            case = self._tables["invst_core.case_record"][action["case_id"]]
            if plan_asset is not None:
                receipt["asset_source_mode"] = plan_asset["mode"]
                receipt["asset_version_or_candidate_digest"] = plan_asset["version_or_digest"]
            elif case["asset_mode"] == "APPROVED":
                asset = self._tables["invst_asset.approved_asset_bundle_version"][
                    case["asset_bundle_version_id"]
                ]
                receipt["asset_source_mode"] = "APPROVED"
                receipt["asset_version_or_candidate_digest"] = asset["version"]
            else:
                candidate = self._tables["invst_asset.candidate_working_copy"][case["candidate_id"]]
                receipt["asset_source_mode"] = "CANDIDATE"
                receipt["asset_version_or_candidate_digest"] = candidate["content_digest"]
            self._tables["invst_query.receipt"][receipt_id] = receipt
            journal_id = new_uuid7()
            self._tables["invst_query.raw_ingest_journal"][journal_id] = {
                "journal_id": journal_id,
                "attempt_id": attempt_id,
                "deployment_id": case["deployment_id"],
                "case_id": action["case_id"],
                "object_key_digest": canonical_digest(object_metadata["internal_object_locator"]),
                "internal_recovery_json": {
                    "raw_object_id": str(raw_object_id),
                    "receipt_id": str(receipt_id),
                },
                "state": "RECEIPT_LINKED",
                "created_at": now,
                "updated_at": now,
            }
            canonical_success = action["canonical_receipt_id"] is None
            usage = actual_usage or {
                "calls": 1,
                "rows": len(record_index),
                "bytes": int(object_metadata["size_bytes"]),
                "cost_units": 1,
            }
            attempt.update(
                {
                    "state": "SUCCEEDED" if canonical_success else "DUPLICATE_SUCCESS",
                    "actual_calls": int(usage["calls"]),
                    "actual_rows": int(usage["rows"]),
                    "actual_bytes": int(usage["bytes"]),
                    "actual_cost_units": int(usage["cost_units"]),
                    "call_finished_at": now,
                    "receipt_id": receipt_id,
                }
            )
            if not canonical_success:
                event = next(
                    (
                        row
                        for row in self._tables["invst_agent.wakeup_event"].values()
                        if row["kind"] == "ROUND_BARRIER"
                        and row["source_ref"] == str(action["round_id"])
                    ),
                    None,
                )
                return deepcopy(event or {"kind": "DUPLICATE_SUCCESS", "receipt_id": receipt_id})
            action["state"] = "SUCCEEDED"
            action["canonical_receipt_id"] = receipt_id
            action["lease_owner"] = None
            action["lease_token"] = None
            action["lease_expires_at"] = None
            round_row = self._tables["invst_core.round_record"][action["round_id"]]
            pending = any(
                row["round_id"] == action["round_id"]
                and row["state"] not in {"SUCCEEDED", "EMPTY", "FAILED", "BLOCKED", "CANCELLED"}
                for row in self._tables["invst_query.query_action"].values()
            )
            if pending:
                return {"kind": "ACTION_TERMINAL", "receipt_id": receipt_id}
            round_row["state"] = "EVIDENCE_REVIEW"
            dispatch = self._dispatch_for_case(action["case_id"])
            case = self._tables["invst_core.case_record"][action["case_id"]]
            case["lifecycle_status"] = "RUNNING"
            case["sop_phase"] = "REVIEWING"
            case["state_version"] += 1
            case["waiting_reason"] = None
            case["waiting_ref"] = None
            event = self._insert_wakeup(
                event_id=new_uuid7(),
                case_id=action["case_id"],
                dispatch_id=dispatch["dispatch_id"],
                kind="ROUND_BARRIER",
                source_ref=str(action["round_id"]),
                source_state_version=case["state_version"],
                dedupe_key=(
                    f"{action['case_id']}:ROUND_BARRIER:{action['round_id']}:{case['state_version']}"
                ),
            )
            return deepcopy(event)

    def receipt_for_case(self, case_id: UUID) -> Row:
        with self._lock:
            receipts = self.receipts_for_case(case_id)
            if not receipts:
                raise DomainFailure(
                    ErrorScope.SYSTEM_CONSISTENCY,
                    "RECEIPT_MISSING",
                    "Canonical successful action has no Receipt",
                )
            return receipts[-1]

    def fail_action(self, *, attempt_id: UUID, error_code: str) -> None:
        with self._atomic():
            attempt = self._tables["invst_query.query_attempt"][attempt_id]
            action = self._tables["invst_query.query_action"][attempt["action_id"]]
            round_row = self._tables["invst_core.round_record"][action["round_id"]]
            case = self._tables["invst_core.case_record"][action["case_id"]]
            attempt.update(
                {
                    "state": "FAILED",
                    "call_finished_at": datetime.now(UTC),
                    "error_scope": "CASE_SCOPED",
                    "error_code": error_code,
                    "provider_error_digest": canonical_digest(
                        {"attempt_id": str(attempt_id), "error_code": error_code}
                    ),
                }
            )
            action.update(
                {
                    "state": "BLOCKED",
                    "error_scope": "CASE_SCOPED",
                    "error_code": error_code,
                    "lease_owner": None,
                    "lease_token": None,
                    "lease_expires_at": None,
                }
            )
            round_row.update(
                {
                    "state": "BLOCKED",
                    "error_scope": "CASE_SCOPED",
                    "error_code": error_code,
                    "ended_at": datetime.now(UTC),
                }
            )
            case.update(
                {
                    "lifecycle_status": "TERMINAL",
                    "sop_phase": "TERMINAL",
                    "investigation_result": "BLOCKED",
                    "state_version": int(case["state_version"]) + 1,
                    "block_scope": "CASE_SCOPED",
                    "terminal_reason_code": error_code,
                    "terminal_at": datetime.now(UTC),
                    "waiting_reason": None,
                    "waiting_ref": None,
                }
            )
            dispatch = self._dispatch_for_case(action["case_id"])
            dispatch["runtime_status"] = "FAILED"
            dispatch["terminal_at"] = case["terminal_at"]

    def receipts_for_case(self, case_id: UUID) -> list[Row]:
        with self._lock:
            result: list[Row] = []
            rounds = self._tables["invst_core.round_record"]
            for action in sorted(
                (
                    row
                    for row in self._tables["invst_query.query_action"].values()
                    if row["case_id"] == case_id and row["canonical_receipt_id"] is not None
                ),
                key=lambda row: rounds[row["round_id"]]["round_no"],
            ):
                receipt = self._tables["invst_query.receipt"][action["canonical_receipt_id"]]
                if receipt["validation_status"] == "VALID":
                    item = deepcopy(receipt)
                    item["action_id"] = action["action_id"]
                    item["round_id"] = action["round_id"]
                    item["round_no"] = rounds[action["round_id"]]["round_no"]
                    result.append(item)
            return result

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
    ) -> None:
        if result not in {"ALLOWED", "DENIED", "BLOCKED"}:
            raise ValueError("invalid raw evidence access result")
        access_id = new_uuid7()
        self.seed(
            "invst_audit.raw_evidence_access",
            access_id,
            {
                "access_id": access_id,
                "deployment_id": deployment_id,
                "case_id": case_id,
                "receipt_id": receipt_id,
                "actor_id": actor_id,
                "purpose": purpose,
                "selector_digest": canonical_digest(record_selectors),
                "field_path_digest": canonical_digest(field_paths),
                "result": result,
                "created_at": datetime.now(UTC),
            },
        )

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
    ) -> UUID:
        with self._atomic():
            activation = self._tables["invst_agent.agent_activation"][activation_id]
            case = self._tables["invst_core.case_record"][activation["case_id"]]
            round_row = max(
                (
                    row
                    for row in self._tables["invst_core.round_record"].values()
                    if row["case_id"] == case["case_id"] and row["state"] == "EVIDENCE_REVIEW"
                ),
                key=lambda row: int(row["round_no"]),
            )
            if (
                expected_state_version is not None
                and case["state_version"] != expected_state_version
            ):
                raise DomainFailure(
                    ErrorScope.ACTION_LOCAL,
                    "STALE_STATE",
                    "Canonical case version changed before round commit",
                )
            effect_key = f"round-commit:{round_row['round_id']}:{round_row['input_commit_id']}"
            existing = next(
                (
                    row
                    for row in self._tables["invst_core.case_commit"].values()
                    if row["effect_key"] == effect_key
                ),
                None,
            )
            if existing is not None:
                return existing["commit_id"]
            if case["current_commit_id"] != round_row["input_commit_id"]:
                raise DomainFailure(
                    ErrorScope.SYSTEM_CONSISTENCY,
                    "ROUND_COMMIT_INPUT_MISMATCH",
                    "Round input commit is no longer canonical",
                )
            commit_id = new_uuid7()
            commit_seq = case["current_commit_seq"] + 1
            graph_digest = canonical_digest(graph)
            self._tables["invst_core.case_commit"][commit_id] = {
                "commit_id": commit_id,
                "case_id": case["case_id"],
                "commit_seq": commit_seq,
                "parent_commit_id": case["current_commit_id"],
                "round_id": round_row["round_id"],
                "tree_version": commit_seq,
                "graph_version": commit_seq,
                "change_set_digest": graph_digest,
                "action_set_digest": round_row["action_set_digest"],
                "effect_key": effect_key,
                "committed_at": datetime.now(UTC),
            }
            previous_tree = next(
                row["tree_document"]
                for row in self._tables["invst_core.investigation_tree_version"].values()
                if row["commit_id"] == case["current_commit_id"]
            )
            receipt_refs = [
                UUID(str(receipt["receipt_id"]))
                for receipt in self._tables["invst_query.receipt"].values()
                if self._tables["invst_query.query_action"][
                    self._tables["invst_query.query_attempt"][receipt["attempt_id"]]["action_id"]
                ]["round_id"]
                == round_row["round_id"]
            ]
            tree_document = commit_investigation_tree(
                previous_tree,
                case_id=case["case_id"],
                round_id=round_row["round_id"],
                round_no=int(round_row["round_no"]),
                receipt_refs=receipt_refs,
                admitted_fact_refs=[UUID(str(item["fact_id"])) for item in graph["facts"]],
                planning_output=planning_output,
                evidence_review_output=evidence_review_output,
                continue_investigation=continue_investigation,
            ).model_dump(mode="json")
            self._tables["invst_core.investigation_tree_version"][commit_id] = {
                "case_id": case["case_id"],
                "tree_version": commit_seq,
                "commit_id": commit_id,
                "commit_seq": commit_seq,
                "tree_document": tree_document,
                "document_digest": canonical_digest(tree_document),
            }
            if evidence_review_output is not None:
                review_batch_id = new_uuid7()
                receipt_set_digest = canonical_digest(sorted(str(item) for item in receipt_refs))
                self._tables["invst_core.evidence_review_batch"][review_batch_id] = {
                    "review_batch_id": review_batch_id,
                    "case_id": case["case_id"],
                    "round_id": round_row["round_id"],
                    "receipt_set_json": [str(item) for item in receipt_refs],
                    "receipt_set_digest": receipt_set_digest,
                    "input_commit_id": case["current_commit_id"],
                    "activation_id": activation_id,
                    "model_invocation_id": model_invocation_id,
                    "state": "COMMITTED",
                    "output_json": deepcopy(dict(evidence_review_output)),
                    "output_digest": canonical_digest(evidence_review_output),
                    "output_commit_id": commit_id,
                    "committed_at": datetime.now(UTC),
                }
                for index, inference in enumerate(
                    evidence_review_output.get("semantic_inferences", [])
                ):
                    hypothesis_id = new_uuid7()
                    self._tables["invst_core.hypothesis"][hypothesis_id] = {
                        "hypothesis_id": hypothesis_id,
                        "case_id": case["case_id"],
                        "review_batch_id": review_batch_id,
                        "first_commit_id": commit_id,
                        "inference_type": inference["inference_type"],
                        "statement": inference["statement"],
                        "suggested_gap": inference["suggested_gap"],
                        "confidence": inference["confidence"],
                        "supporting_bindings_json": inference.get(
                            "supporting_raw_bindings", []
                        ),
                        "hypothesis_digest": canonical_digest([index, inference]),
                        "created_at": datetime.now(UTC),
                    }
            self._tables["invst_core.evidence_graph_version"][commit_id] = {
                "case_id": case["case_id"],
                "graph_version": commit_seq,
                "commit_id": commit_id,
                "commit_seq": commit_seq,
                "entity_count": len(graph["entities"]),
                "relation_count": len(graph["relations"]),
                "fact_count": len(graph["facts"]),
                "digest": graph_digest,
            }
            for entity in graph["entities"]:
                entity_row = dict(entity)
                self._tables["invst_core.evidence_entity"].setdefault(
                    entity_row["entity_id"], entity_row
                )
            for fact in graph["facts"]:
                fact_row = dict(fact)
                fact_row["admitted_commit_id"] = commit_id
                if fact_row["fact_id"] in self._tables["invst_core.observed_fact"]:
                    continue
                self._tables["invst_core.observed_fact"][fact_row["fact_id"]] = fact_row
                binding = dict(fact_row.pop("binding"))
                binding_id = new_uuid7()
                self._tables["invst_core.observed_fact_binding"][binding_id] = {
                    "binding_id": binding_id,
                    "fact_id": fact_row["fact_id"],
                    **binding,
                }
            for relation in graph["relations"]:
                relation_row = dict(relation)
                existing_relation = next(
                    (
                        item
                        for item in self._tables["invst_core.evidence_relation"].values()
                        if item["case_id"] == relation_row["case_id"]
                        and item["from_entity_id"] == relation_row["from_entity_id"]
                        and item["to_entity_id"] == relation_row["to_entity_id"]
                        and item["relation_type"] == relation_row["relation_type"]
                    ),
                    None,
                )
                if existing_relation is None:
                    self._tables["invst_core.evidence_relation"][
                        relation_row["relation_id"]
                    ] = relation_row
                    existing_relation = relation_row
                support_exists = any(
                    item["relation_id"] == existing_relation["relation_id"]
                    and item["observed_fact_id"] == relation_row["support_fact_id"]
                    for item in self._tables["invst_core.relation_fact_support"].values()
                )
                if not support_exists:
                    support_id = new_uuid7()
                    self._tables["invst_core.relation_fact_support"][support_id] = {
                        "support_id": support_id,
                        "relation_id": existing_relation["relation_id"],
                        "observed_fact_id": relation_row["support_fact_id"],
                    }
            outbox_id = new_uuid7()
            self._tables["invst_projection.graph_projection_outbox"][outbox_id] = {
                "outbox_id": outbox_id,
                "case_id": case["case_id"],
                "commit_id": commit_id,
                "commit_seq": commit_seq,
                "payload_digest": graph_digest,
                "state": "PENDING",
                "created_at": datetime.now(UTC),
            }
            round_row["state"] = "COMMITTED"
            round_row["output_commit_id"] = commit_id
            round_row["ended_at"] = datetime.now(UTC)
            case["current_commit_id"] = commit_id
            case["current_commit_seq"] = commit_seq
            case["lifecycle_status"] = "RUNNING"
            case["sop_phase"] = "PLANNING" if continue_investigation else "CONCLUDING"
            case["state_version"] += 1
            case["waiting_reason"] = None
            case["waiting_ref"] = None
            self._record_sop_decision(
                activation=activation,
                semantic_action="SUBMIT_EVIDENCE_REVIEW",
                output_state_version=case["state_version"],
                effect_key=effect_key,
                effect_refs=[str(commit_id)],
            )
            return commit_id

    def enact_success(
        self,
        *,
        activation_id: UUID,
        report: AlertTracingReport,
        proof: Mapping[str, Any],
        conclusion_candidate: Mapping[str, Any] | None = None,
        model_invocation_id: UUID | None = None,
    ) -> tuple[Row, bool]:
        with self._atomic():
            activation = self._tables["invst_agent.agent_activation"][activation_id]
            case = self._tables["invst_core.case_record"][activation["case_id"]]
            effect_key = f"terminal-success:{case['case_id']}:{case['current_commit_id']}"
            existing = next(
                (
                    row
                    for row in self._tables["invst_core.case_outcome_effect"].values()
                    if row["effect_key"] == effect_key
                ),
                None,
            )
            if existing is not None:
                return deepcopy(existing), False
            if not proof["valid"]:
                raise DomainFailure(
                    ErrorScope.CASE_SCOPED,
                    "CONCLUSION_NOT_QUALIFIED",
                    "Conclusion proof did not qualify",
                )
            if case["asset_mode"] == "CANDIDATE" and not any(
                row["case_id"] == case["case_id"] and row["decision"] == "APPROVE"
                for row in self._tables["invst_governance.case_escalation_decision"].values()
            ):
                raise DomainFailure(
                    ErrorScope.CASE_SCOPED,
                    "CASE_ESCALATION_APPROVAL_REQUIRED",
                    "Candidate-mode success requires an approved case escalation decision",
                )
            conclusion_candidate_id = None
            if conclusion_candidate is not None:
                conclusion_candidate_id = new_uuid7()
                self._tables["invst_core.conclusion_candidate"][conclusion_candidate_id] = {
                    "conclusion_candidate_id": conclusion_candidate_id,
                    "case_id": case["case_id"],
                    "commit_id": case["current_commit_id"],
                    "activation_id": activation_id,
                    "model_invocation_id": model_invocation_id,
                    "strategy_version_ref": report.strategy_version_ref,
                    "repair_index": 0,
                    "candidate_json": deepcopy(dict(conclusion_candidate)),
                    "candidate_digest": canonical_digest(conclusion_candidate),
                    "state": "VERIFIED",
                    "created_at": datetime.now(UTC),
                }
                conclusion_attempt_id = new_uuid7()
                self._tables["invst_core.conclusion_attempt"][conclusion_attempt_id] = {
                    "conclusion_attempt_id": conclusion_attempt_id,
                    "conclusion_candidate_id": conclusion_candidate_id,
                    "attempt_index": 1,
                    "verifier_version": "conclusion-verifier.v1",
                    "result": "VALID",
                    "failure_codes": list(proof.get("failure_codes", [])),
                    "result_digest": canonical_digest(proof),
                    "created_at": datetime.now(UTC),
                }
            proof_id = new_uuid7()
            self._tables["invst_core.conclusion_proof"][proof_id] = {
                "proof_id": proof_id,
                "case_id": case["case_id"],
                "commit_id": case["current_commit_id"],
                "conclusion_candidate_id": conclusion_candidate_id,
                **dict(proof),
                "strategy_version_ref": report.strategy_version_ref,
                "created_at": datetime.now(UTC),
            }
            effect_id = new_uuid7()
            effect: Row = {
                "effect_id": effect_id,
                "case_id": case["case_id"],
                "effect_type": "ESCALATE_ALERT",
                "effect_key": effect_key,
                "external_idempotency_key": canonical_digest(
                    [case["deployment_id"], case["alert_external_ref"], proof_id]
                ),
                "state": "PENDING",
                "provider_ref": None,
                "created_at": datetime.now(UTC),
            }
            self._tables["invst_core.case_outcome_effect"][effect_id] = effect
            report_row = report.model_copy(
                update={"external_action_status": ExternalActionStatus.PENDING}
            ).model_dump(mode="python")
            self._tables["invst_core.case_report"][case["case_id"]] = report_row
            case["lifecycle_status"] = "TERMINAL"
            case["sop_phase"] = "TERMINAL"
            case["investigation_result"] = "SUCCEEDED"
            case["external_action_status"] = "PENDING"
            case["state_version"] += 1
            case["terminal_at"] = datetime.now(UTC)
            dispatch = self._dispatch_for_case(case["case_id"])
            dispatch["runtime_status"] = "TERMINAL"
            dispatch["terminal_at"] = datetime.now(UTC)
            self._record_sop_decision(
                activation=activation,
                semantic_action="SUBMIT_CONCLUSION_CANDIDATE",
                output_state_version=case["state_version"],
                effect_key=effect_key,
                effect_refs=[str(proof_id), str(effect_id)],
            )
            self._finish_activation(activation, "COMPLETED", None, case)
            return deepcopy(effect), True

    def confirm_escalation(self, effect_id: UUID, provider_ref: str) -> None:
        with self._atomic():
            effect = self._tables["invst_core.case_outcome_effect"][effect_id]
            if effect["state"] == "CONFIRMED":
                return
            effect["state"] = "CONFIRMED"
            effect["provider_ref"] = provider_ref
            case = self._tables["invst_core.case_record"][effect["case_id"]]
            case["external_action_status"] = "ESCALATED"
            report = self._tables["invst_core.case_report"][case["case_id"]]
            report["external_action_status"] = "ESCALATED"

    def finish_terminal_recovery(self, activation_id: UUID) -> None:
        with self._atomic():
            activation = self._tables["invst_agent.agent_activation"][activation_id]
            case = self._tables["invst_core.case_record"][activation["case_id"]]
            self._finish_activation(activation, "SUPERSEDED", "STALE_STATE", case)

    def _record_sop_decision(
        self,
        *,
        activation: Row,
        semantic_action: str,
        output_state_version: int,
        effect_key: str,
        effect_refs: list[str],
    ) -> None:
        if any(
            row["effect_key"] == effect_key
            for row in self._tables["invst_agent.sop_decision"].values()
        ):
            return
        decision_id = new_uuid7()
        self._tables["invst_agent.sop_decision"][decision_id] = {
            "sop_decision_id": decision_id,
            "case_id": activation["case_id"],
            "activation_id": activation["activation_id"],
            "tool_call_id": f"fake:{semantic_action.lower()}",
            "input_state_version": activation["input_state_version"],
            "input_phase": activation["input_phase"],
            "semantic_action": semantic_action,
            "payload_ref": f"payload:{effect_key}",
            "payload_digest": canonical_digest(effect_refs),
            "rationale": "deterministic T-002 semantic driver",
            "result": "ACCEPTED",
            "output_state_version": output_state_version,
            "effect_key": effect_key,
            "effect_refs": effect_refs,
            "created_at": datetime.now(UTC),
        }

    def _finish_activation(
        self, activation: Row, state: str, yield_reason: str | None, case: Row
    ) -> None:
        activation["state"] = state
        activation["output_state_version"] = case["state_version"]
        activation["output_phase"] = case["sop_phase"]
        activation["yield_reason"] = yield_reason
        activation["ended_at"] = datetime.now(UTC)
        activation["lease_owner"] = None
        activation["lease_token"] = None
        activation["lease_expires_at"] = None

    def _supersede_activation(self, activation: Row, reason: str) -> None:
        case = self._tables["invst_core.case_record"][activation["case_id"]]
        self._finish_activation(activation, "SUPERSEDED", reason, case)

    def enqueue_recovery(self, case_id: UUID) -> Row:
        with self._atomic():
            case = self._tables["invst_core.case_record"][case_id]
            dispatch = self._dispatch_for_case(case_id)
            return deepcopy(
                self._insert_wakeup(
                    event_id=new_uuid7(),
                    case_id=case_id,
                    dispatch_id=dispatch["dispatch_id"],
                    kind="RECOVERY",
                    source_ref=str(case["current_commit_id"]),
                    source_state_version=case["state_version"],
                    dedupe_key=f"{case_id}:RECOVERY:{case['state_version']}",
                )
            )

    def enqueue_duplicate(self, event: Mapping[str, Any]) -> Row:
        with self._atomic():
            return deepcopy(
                self._insert_wakeup(
                    event_id=new_uuid7(),
                    case_id=event["case_id"],
                    dispatch_id=event["dispatch_id"],
                    kind=event["kind"],
                    source_ref=event["source_ref"],
                    source_state_version=event["source_state_version"],
                    dedupe_key=event["dedupe_key"],
                )
            )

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
    ) -> Row:
        with self._atomic():
            existing = next(
                (
                    row
                    for row in self._tables["invst_asset.candidate_working_copy"].values()
                    if row["deployment_id"] == deployment_id
                    and row["data_source_instance_id"] == data_source_instance_id
                    and row["status"] == "ACTIVE"
                ),
                None,
            )
            if existing is not None and existing["content_digest"] == content_digest:
                return self._candidate_contract_row(existing)
            current_digest = existing["content_digest"] if existing is not None else None
            if current_digest != expected_base_digest:
                raise DomainFailure(
                    ErrorScope.ACTION_LOCAL,
                    "CANDIDATE_CONFLICT",
                    "Candidate base digest changed; reread before replacing",
                )
            now = datetime.now(UTC)
            if existing is None:
                candidate_id = new_uuid7()
                existing = {
                    "candidate_id": candidate_id,
                    "deployment_id": deployment_id,
                    "data_source_instance_id": data_source_instance_id,
                    "status": "ACTIVE",
                }
                self._tables["invst_asset.candidate_working_copy"][candidate_id] = existing
            existing.update(
                {
                    "capability_snapshot_id": capability_snapshot_id,
                    "adapter_json": deepcopy(dict(adapter)),
                    "strategy_json": deepcopy(dict(strategy)),
                    "combination_json": deepcopy(dict(combination)),
                    "content_digest": content_digest,
                    "updated_at": now,
                    "updated_by_invocation_id": invocation_id,
                }
            )
            change_id = new_uuid7()
            self._tables["invst_audit.candidate_digest_change"][change_id] = {
                "change_id": change_id,
                "candidate_id": existing["candidate_id"],
                "old_digest": current_digest,
                "new_digest": content_digest,
                "invocation_id": invocation_id,
                "changed_at": now,
            }
            return self._candidate_contract_row(existing)

    @staticmethod
    def _candidate_contract_row(row: Mapping[str, Any]) -> Row:
        return {
            "candidate_id": row["candidate_id"],
            "deployment_id": row["deployment_id"],
            "data_source_instance_id": row["data_source_instance_id"],
            "capability_snapshot_id": row["capability_snapshot_id"],
            "content_digest": row["content_digest"],
            "status": row["status"],
            "adapter": deepcopy(row["adapter_json"]),
            "strategy": deepcopy(row["strategy_json"]),
            "combination": deepcopy(row["combination_json"]),
        }

    def prepare_review(
        self,
        *,
        case_id: UUID,
        proof_id: UUID,
        candidate_id: UUID,
        candidate_digest: str,
        display_refs: Mapping[str, Any],
        effect_key: str,
    ) -> Row:
        with self._atomic():
            existing = next(
                (
                    row
                    for row in self._tables["invst_governance.review_session"].values()
                    if row["effect_key"] == effect_key
                ),
                None,
            )
            if existing is not None:
                return self._review_contract_row(existing)
            case = self._tables["invst_core.case_record"][case_id]
            proof = self._tables["invst_core.conclusion_proof"].get(proof_id)
            candidate = self._tables["invst_asset.candidate_working_copy"].get(candidate_id)
            if case["asset_mode"] != "CANDIDATE" or case.get("candidate_id") != candidate_id:
                raise DomainFailure(
                    ErrorScope.CASE_SCOPED,
                    "CANDIDATE_CASE_MISMATCH",
                    "Review candidate is not pinned to the case",
                )
            if proof is None or proof["case_id"] != case_id or not proof["valid"]:
                raise DomainFailure(
                    ErrorScope.CASE_SCOPED,
                    "CONCLUSION_NOT_QUALIFIED",
                    "Candidate review requires a valid proof for this case",
                )
            if candidate is None or candidate["content_digest"] != candidate_digest:
                raise DomainFailure(
                    ErrorScope.ACTION_LOCAL,
                    "STALE_REVIEW",
                    "Candidate digest changed before review preparation",
                )
            review_id = new_uuid7()
            review_digest = canonical_digest(
                [case_id, proof_id, candidate_id, candidate_digest, display_refs]
            )
            review: Row = {
                "review_session_id": review_id,
                "case_id": case_id,
                "proof_id": proof_id,
                "candidate_id": candidate_id,
                "candidate_digest": candidate_digest,
                "display_refs_json": deepcopy(dict(display_refs)),
                "review_digest": review_digest,
                "effect_key": effect_key,
                "status": "OPEN",
                "created_at": datetime.now(UTC),
                "submitted_at": None,
            }
            self._tables["invst_governance.review_session"][review_id] = review
            case["lifecycle_status"] = "WAITING_HUMAN"
            case["sop_phase"] = "CONCLUDING"
            case["state_version"] += 1
            case["waiting_reason"] = "WAITING_HUMAN"
            case["waiting_ref"] = str(review_id)
            return self._review_contract_row(review)

    def _review_contract_row(self, row: Mapping[str, Any]) -> Row:
        case = self._tables["invst_core.case_record"][row["case_id"]]
        return {
            "review_session_id": row["review_session_id"],
            "case_id": row["case_id"],
            "proof_id": row["proof_id"],
            "candidate_id": row["candidate_id"],
            "candidate_digest": row["candidate_digest"],
            "review_digest": row["review_digest"],
            "state_version": case["state_version"],
        }

    def submit_review_decisions(self, request: Mapping[str, Any]) -> Row:
        stale = False
        result: Row | None = None
        with self._atomic():
            review = self._tables["invst_governance.review_session"][request["review_session_id"]]
            case = self._tables["invst_core.case_record"][review["case_id"]]
            candidate = self._tables["invst_asset.candidate_working_copy"][review["candidate_id"]]
            actor = request["actor"]
            if actor["deployment_id"] != case["deployment_id"]:
                raise DomainFailure(
                    ErrorScope.CASE_SCOPED,
                    "APPROVAL_DENIED",
                    "Reviewer is outside the deployment scope",
                )
            if (
                request["review_digest"] != review["review_digest"]
                or request["current_candidate_digest"] != candidate["content_digest"]
                or review["candidate_digest"] != candidate["content_digest"]
            ):
                review["status"] = "STALE"
                stale = True
            else:
                roles = set(actor["roles"])
                case_decision_id = self._put_memory_decision(
                    table="invst_governance.case_escalation_decision",
                    decision=request.get("case_escalation"),
                    required_role="CASE_REVIEWER",
                    roles=roles,
                    base={
                        "review_session_id": review["review_session_id"],
                        "case_id": case["case_id"],
                        "proof_id": review["proof_id"],
                        "review_digest": review["review_digest"],
                        "actor_id": actor["actor_id"],
                    },
                )
                asset_decision_id = self._put_memory_decision(
                    table="invst_governance.asset_promotion_decision",
                    decision=request.get("asset_promotion"),
                    required_role="ASSET_APPROVER",
                    roles=roles,
                    base={
                        "review_session_id": review["review_session_id"],
                        "candidate_id": candidate["candidate_id"],
                        "candidate_digest": candidate["content_digest"],
                        "capability_snapshot_id": candidate["capability_snapshot_id"],
                        "actor_id": actor["actor_id"],
                    },
                )
                approved_id = self._promote_memory_candidate(
                    candidate, asset_decision_id, request.get("asset_promotion")
                )
                review["status"] = "SUBMITTED"
                review["submitted_at"] = datetime.now(UTC)
                if case["lifecycle_status"] == "WAITING_HUMAN":
                    case["lifecycle_status"] = "RUNNING"
                    case["state_version"] += 1
                    case["waiting_reason"] = None
                    case["waiting_ref"] = None
                dispatch = self._dispatch_for_case(case["case_id"])
                event = self._insert_wakeup(
                    event_id=new_uuid7(),
                    case_id=case["case_id"],
                    dispatch_id=dispatch["dispatch_id"],
                    kind="APPROVAL",
                    source_ref=str(review["review_session_id"]),
                    source_state_version=case["state_version"],
                    dedupe_key=(
                        f"{case['case_id']}:APPROVAL:{review['review_session_id']}:"
                        f"{review['review_digest']}"
                    ),
                )
                result = {
                    "review_session_id": review["review_session_id"],
                    "case_decision_id": case_decision_id,
                    "asset_decision_id": asset_decision_id,
                    "approved_asset_version_id": approved_id,
                    "wakeup_event_id": event["event_id"],
                    "subagent_thread_id": dispatch["subagent_thread_id"],
                }
        if stale:
            raise DomainFailure(
                ErrorScope.ACTION_LOCAL,
                "STALE_REVIEW",
                "Review or candidate digest changed after the page was loaded",
            )
        if result is None:
            raise RuntimeError("decision transaction produced no result")
        return result

    def _put_memory_decision(
        self,
        *,
        table: str,
        decision: Mapping[str, Any] | None,
        required_role: str,
        roles: set[str],
        base: Mapping[str, Any],
    ) -> UUID | None:
        if decision is None:
            return None
        if required_role not in roles:
            raise DomainFailure(
                ErrorScope.CASE_SCOPED,
                "APPROVAL_DENIED",
                f"Decision requires {required_role}",
            )
        existing = next(
            (
                row
                for row in self._tables[table].values()
                if row["effect_key"] == decision["effect_key"]
            ),
            None,
        )
        if existing is not None:
            if existing["decision"] != decision["decision"]:
                raise DomainFailure(
                    ErrorScope.ACTION_LOCAL,
                    "IDEMPOTENCY_MISMATCH",
                    "Decision effect key was reused with different content",
                )
            return existing["decision_id"]
        decision_id = new_uuid7()
        self._tables[table][decision_id] = {
            "decision_id": decision_id,
            **dict(base),
            **dict(decision),
            "created_at": datetime.now(UTC),
        }
        return decision_id

    def _promote_memory_candidate(
        self,
        candidate: Row,
        decision_id: UUID | None,
        decision: Mapping[str, Any] | None,
    ) -> UUID | None:
        if decision_id is None or decision is None or decision["decision"] != "APPROVE":
            return None
        existing = next(
            (
                row
                for row in self._tables["invst_asset.approved_asset_bundle_version"].values()
                if row.get("source_candidate_id") == candidate["candidate_id"]
                and row["approved_candidate_digest"] == candidate["content_digest"]
            ),
            None,
        )
        if existing is not None:
            return existing["asset_bundle_version_id"]
        asset_id = new_uuid7()
        self._tables["invst_asset.approved_asset_bundle_version"][asset_id] = {
            "asset_bundle_version_id": asset_id,
            "deployment_id": candidate["deployment_id"],
            "source_candidate_id": candidate["candidate_id"],
            "approved_candidate_digest": candidate["content_digest"],
            "adapter_json": deepcopy(candidate["adapter_json"]),
            "strategy_json": deepcopy(candidate["strategy_json"]),
            "combination_json": deepcopy(candidate["combination_json"]),
            "capability_compatibility_json": {
                "capability_snapshot_id": str(candidate["capability_snapshot_id"])
            },
            "version": f"candidate-{candidate['content_digest'][:12]}",
            "strategy_version_ref": f"candidate:{candidate['content_digest']}",
            "approved_by_decision_id": decision_id,
            "approved_at": datetime.now(UTC),
            "status": "APPROVED",
        }
        candidate["status"] = "PROMOTED"
        return asset_id

    def revoke_asset_version(
        self, asset_bundle_version_id: UUID, *, actor_id: str, reason: str, effect_key: str
    ) -> None:
        with self._atomic():
            if any(
                row["effect_key"] == effect_key
                for row in self._tables["invst_governance.asset_revocation"].values()
            ):
                return
            asset = self._tables["invst_asset.approved_asset_bundle_version"][
                asset_bundle_version_id
            ]
            asset["status"] = "REVOKED"
            revocation_id = new_uuid7()
            self._tables["invst_governance.asset_revocation"][revocation_id] = {
                "revocation_id": revocation_id,
                "asset_bundle_version_id": asset_bundle_version_id,
                "actor_id": actor_id,
                "reason": reason,
                "effective_at": datetime.now(UTC),
                "effect_key": effect_key,
            }

    def load_approved_asset(self, deployment_id: UUID) -> Row | None:
        with self._lock:
            assets = [
                row
                for row in self._tables["invst_asset.approved_asset_bundle_version"].values()
                if row["deployment_id"] == deployment_id and row["status"] == "APPROVED"
            ]
            if not assets:
                return None
            return deepcopy(max(assets, key=lambda row: str(row.get("approved_at", ""))))

    def claim_projection(self, owner: str) -> Row | None:
        with self._atomic():
            now = datetime.now(UTC)
            row = next(
                (
                    item
                    for item in sorted(
                        self._tables["invst_projection.graph_projection_outbox"].values(),
                        key=lambda item: (item["case_id"].int, item["commit_seq"]),
                    )
                    if item["state"] == "PENDING"
                    or (
                        item["state"] == "LEASED"
                        and item.get("lease_expires_at") is not None
                        and item["lease_expires_at"] <= now
                    )
                ),
                None,
            )
            if row is None:
                return None
            row["state"] = "LEASED"
            row["attempts"] = row.get("attempts", 0) + 1
            row["lease_token"] = str(new_uuid7())
            row["lease_owner"] = owner
            row["lease_expires_at"] = now + timedelta(seconds=60)
            return deepcopy(row)

    def canonical_graph_at_commit(self, case_id: UUID, commit_id: UUID) -> Row:
        with self._lock:
            commit = self._tables["invst_core.case_commit"].get(commit_id)
            if commit is None or commit["case_id"] != case_id:
                raise KeyError(commit_id)
            target_seq = int(commit["commit_seq"])
            commits = {
                item["commit_id"]: int(item["commit_seq"])
                for item in self._tables["invst_core.case_commit"].values()
                if item["case_id"] == case_id
            }
            entities = [
                deepcopy(item)
                for item in self._tables["invst_core.evidence_entity"].values()
                if item["case_id"] == case_id and int(item["first_commit_seq"]) <= target_seq
            ]
            facts = [
                deepcopy(item)
                for item in self._tables["invst_core.observed_fact"].values()
                if item["case_id"] == case_id
                and commits.get(item.get("admitted_commit_id"), target_seq) <= target_seq
            ]
            relations: list[Row] = []
            for item in self._tables["invst_core.evidence_relation"].values():
                if item["case_id"] != case_id or int(item["first_commit_seq"]) > target_seq:
                    continue
                relation = deepcopy(item)
                relation["support_fact_ids"] = sorted(
                    str(support["observed_fact_id"])
                    for support in self._tables["invst_core.relation_fact_support"].values()
                    if support["relation_id"] == item["relation_id"]
                )
                relation.pop("support_fact_id", None)
                relations.append(relation)
            normalized = self._normalize_graph_collections(entities, facts, relations)
            return {
                "case_id": case_id,
                "commit_id": commit_id,
                "commit_seq": target_seq,
                **normalized,
                "graph_digest": canonical_digest(normalized),
            }

    def investigation_tree_at_commit(self, case_id: UUID, commit_id: UUID) -> Row:
        with self._lock:
            version = next(
                row
                for row in self._tables["invst_core.investigation_tree_version"].values()
                if row["case_id"] == case_id and row["commit_id"] == commit_id
            )
            return deepcopy(version["tree_document"])

    @staticmethod
    def _normalize_graph_collections(
        entities: Sequence[Mapping[str, Any]],
        facts: Sequence[Mapping[str, Any]],
        relations: Sequence[Mapping[str, Any]],
    ) -> Row:
        result: Row = {}
        for name, values in (
            ("entities", entities),
            ("facts", facts),
            ("relations", relations),
        ):
            normalized = json.loads(json.dumps(values, default=str, sort_keys=True))
            normalized.sort(key=canonical_digest)
            result[name] = normalized
        return result

    def complete_projection(self, outbox_id: UUID) -> None:
        with self._atomic():
            outbox = self._tables["invst_projection.graph_projection_outbox"][outbox_id]
            outbox["state"] = "PROJECTED"
            outbox["lease_token"] = None
            outbox["lease_expires_at"] = None
            projected = {
                int(item["commit_seq"])
                for item in self._tables["invst_projection.graph_projection_outbox"].values()
                if item["case_id"] == outbox["case_id"] and item["state"] == "PROJECTED"
            }
            watermark = 0
            while watermark + 1 in projected:
                watermark += 1
            self._tables["invst_projection.projection_watermark"][outbox["case_id"]] = {
                "case_id": outbox["case_id"],
                "highest_contiguous_commit_seq": watermark,
                "updated_at": datetime.now(UTC),
            }

    def projection_watermark(self, case_id: UUID) -> int:
        with self._lock:
            row = self._tables["invst_projection.projection_watermark"].get(case_id)
            return int(row["highest_contiguous_commit_seq"]) if row is not None else 0

    def list_case_commits(self, case_id: UUID) -> list[UUID]:
        with self._lock:
            rows = sorted(
                (
                    row
                    for row in self._tables["invst_core.case_commit"].values()
                    if row["case_id"] == case_id
                ),
                key=lambda row: row["commit_seq"],
            )
            return [row["commit_id"] for row in rows]

    def case_snapshot(self, case_id: UUID) -> Row:
        with self._lock:
            result = deepcopy(self._tables["invst_core.case_record"][case_id])
            if result["asset_mode"] == "CANDIDATE":
                candidate = self._tables["invst_asset.candidate_working_copy"].get(
                    result["candidate_id"]
                )
                result["candidate_digest"] = (
                    candidate["content_digest"] if candidate is not None else None
                )
            return result
