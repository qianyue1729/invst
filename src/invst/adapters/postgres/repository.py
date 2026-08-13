# pyright: reportOptionalSubscript=false
# pyright: reportCallIssue=false
# pyright: reportArgumentType=false
# pyright: reportReturnType=false
# pyright: reportGeneralTypeIssues=false
"""Psycopg implementation of the T-002 canonical repository port."""

import json
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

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


class PostgresCanonicalRepository:
    def __init__(
        self,
        dsn: str,
        *,
        lease_seconds: int = 60,
        deployment_token_limit: int = 1_048_576,
        deployment_wall_time_ms_limit: int = 28_800_000,
        case_token_limit: int = 262_144,
        case_wall_time_ms_limit: int = 7_200_000,
        enforce_token_budget: bool = True,
    ) -> None:
        self._dsn = dsn
        self._lease_seconds = lease_seconds
        self._deployment_token_limit = deployment_token_limit
        self._deployment_wall_time_ms_limit = deployment_wall_time_ms_limit
        self._case_token_limit = case_token_limit
        self._case_wall_time_ms_limit = case_wall_time_ms_limit
        self._enforce_token_budget = enforce_token_budget

    def _connect(self) -> psycopg.Connection[Row]:
        return psycopg.connect(self._dsn, row_factory=dict_row)

    @property
    def dsn(self) -> str:
        """Bounded bootstrap access for application-owned worker adapters."""

        return self._dsn

    def count(self, table: str) -> int:
        allowed = {
            "invst_core.case_record",
            "invst_agent.agent_dispatch",
            "invst_agent.wakeup_event",
            "invst_core.case_commit",
            "invst_core.investigation_tree_version",
            "invst_core.evidence_graph_version",
            "invst_core.observed_fact",
            "invst_core.evidence_relation",
            "invst_projection.graph_projection_outbox",
            "invst_core.case_outcome_effect",
            "invst_query.query_action",
            "invst_query.query_attempt",
            "invst_query.receipt",
            "invst_query.investigation_intent",
            "invst_query.intent_compile_record",
            "invst_agent.model_invocation_audit",
            "invst_core.evidence_review_batch",
            "invst_core.hypothesis",
            "invst_core.conclusion_candidate",
            "invst_core.conclusion_attempt",
            "invst_query.budget_account",
            "invst_query.budget_reservation",
            "invst_query.budget_ledger_entry",
            "invst_query.raw_ingest_journal",
            "invst_asset.candidate_working_copy",
            "invst_audit.candidate_digest_change",
            "invst_audit.raw_evidence_access",
            "invst_governance.review_session",
            "invst_governance.case_escalation_decision",
            "invst_governance.asset_promotion_decision",
            "invst_governance.asset_revocation",
        }
        if table not in allowed:
            raise ValueError("table is not available through the bounded test diagnostic")
        with self._connect() as connection, connection.cursor() as cursor:
            cursor.execute(f"SELECT count(*) AS count FROM {table}")
            return int(cursor.fetchone()["count"])

    def rows(self, table: str) -> list[Row]:
        allowed = {
            "invst_agent.agent_activation",
            "invst_agent.wakeup_event",
            "invst_query.query_action",
            "invst_query.query_attempt",
            "invst_query.receipt",
            "invst_query.investigation_intent",
            "invst_query.intent_compile_record",
            "invst_agent.model_invocation_audit",
            "invst_core.evidence_review_batch",
            "invst_core.hypothesis",
            "invst_core.conclusion_candidate",
            "invst_core.conclusion_attempt",
            "invst_query.budget_account",
            "invst_query.budget_reservation",
            "invst_query.budget_ledger_entry",
            "invst_query.raw_ingest_journal",
            "invst_asset.candidate_working_copy",
            "invst_audit.candidate_digest_change",
            "invst_audit.raw_evidence_access",
            "invst_governance.review_session",
            "invst_governance.case_escalation_decision",
            "invst_governance.asset_promotion_decision",
            "invst_governance.asset_revocation",
        }
        if table not in allowed:
            raise ValueError("table is not available through the bounded test diagnostic")
        with self._connect() as connection, connection.cursor() as cursor:
            cursor.execute(f"SELECT * FROM {table}")
            return list(cursor.fetchall())

    def seed_approved_fixture(self, fixture: Any) -> None:
        now = datetime.now(UTC)
        with self._connect() as connection, connection.cursor() as cursor:
            cursor.execute(
                """
                UPDATE invst_core.deployment
                SET status = 'SUSPENDED'
                WHERE status = 'ACTIVE' AND deployment_id <> %s
                """,
                (fixture.deployment_id,),
            )
            cursor.execute(
                """
                INSERT INTO invst_core.deployment
                    (deployment_id, logical_tenant_key, status, kek_ref)
                VALUES (%s, %s, 'ACTIVE', %s)
                ON CONFLICT (deployment_id) DO UPDATE
                SET status = 'ACTIVE', kek_ref = EXCLUDED.kek_ref
                """,
                (fixture.deployment_id, f"test-{fixture.deployment_id}", "fake-kms/deployment-key"),
            )
            cursor.execute(
                """
                INSERT INTO invst_asset.capability_snapshot
                    (capability_snapshot_id, deployment_id, mcp_identity, mcp_version,
                     schema_fingerprint, permission_fingerprint, tool_index_json,
                     captured_at, expires_at, status)
                VALUES (%s, %s, 'fake-security-events', '1', %s, %s, %s, %s, %s, 'CURRENT')
                ON CONFLICT (capability_snapshot_id) DO NOTHING
                """,
                (
                    fixture.capability_snapshot_id,
                    fixture.deployment_id,
                    "f" * 64,
                    "e" * 64,
                    Jsonb({"fake.read_security_events": {"read_only": True}}),
                    now,
                    now + timedelta(days=1),
                ),
            )
            cursor.execute(
                """
                INSERT INTO invst_asset.data_source_instance
                    (data_source_instance_id, deployment_id, capability_snapshot_id,
                     mcp_identity, mcp_version, connection_profile_ref,
                     permission_fingerprint, retention_bounds, rate_limit_profile, status)
                VALUES (%s, %s, %s, 'fake-security-events', '1', %s, %s, %s, %s, 'ACTIVE')
                ON CONFLICT (data_source_instance_id) DO NOTHING
                """,
                (
                    fixture.data_source_instance_id,
                    fixture.deployment_id,
                    fixture.capability_snapshot_id,
                    "secret://fake-readonly",
                    "e" * 64,
                    Jsonb({"days": 1}),
                    Jsonb({"calls": 10}),
                ),
            )
            cursor.execute(
                """
                INSERT INTO invst_asset.approved_asset_bundle_version
                    (asset_bundle_version_id, deployment_id, approved_candidate_digest,
                     adapter_json, strategy_json, combination_json,
                     capability_compatibility_json, version, strategy_version_ref,
                     approved_at, status)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, 'APPROVED')
                ON CONFLICT (asset_bundle_version_id) DO NOTHING
                """,
                (
                    fixture.asset_bundle_version_id,
                    fixture.deployment_id,
                    canonical_digest(f"approved-asset:{fixture.strategy_version_ref}"),
                    Jsonb({"capability": "fake.read_security_events"}),
                    Jsonb({"minimum_relation_count": 2}),
                    Jsonb(
                        {
                            "adapter": "asset-v1",
                            "strategy": fixture.strategy_version_ref,
                        }
                    ),
                    Jsonb({"schema_fingerprint": "f" * 64}),
                    f"asset:{fixture.strategy_version_ref}",
                    fixture.strategy_version_ref,
                    now,
                ),
            )
            cursor.execute(
                """
                INSERT INTO invst_agent.autonomy_policy_version
                    (autonomy_policy_version_id, deployment_id, version,
                     allowed_actions_by_phase, phase_contract_versions,
                     model_profile_ref, prompt_bundle_ref, max_model_steps,
                     max_tool_calls, max_tokens, max_wall_time_ms, human_gate_policy,
                     content_digest, status, approved_by)
                VALUES (%s, %s, %s, %s, %s, 'fake-model', 'prompt-v1',
                        %s, %s, %s, %s, %s, %s, 'ACTIVE', 'test')
                ON CONFLICT (autonomy_policy_version_id) DO NOTHING
                """,
                (
                    fixture.autonomy_policy_version_id,
                    fixture.deployment_id,
                    f"autonomy:{fixture.strategy_version_ref}",
                    Jsonb({"PLANNING": ["SUBMIT_INVESTIGATION_INTENTS"]}),
                    Jsonb({"frontier-planning": "v1", "evidence-review": "v1"}),
                    int(getattr(fixture, "max_model_steps", 12)),
                    int(getattr(fixture, "max_tool_calls", 16)),
                    int(getattr(fixture, "max_tokens", 10_000)),
                    int(getattr(fixture, "max_wall_time_ms", 120_000)),
                    Jsonb({"candidate_requires_human": True}),
                    canonical_digest(
                        [
                            "autonomy-v1",
                            str(fixture.deployment_id),
                            str(fixture.autonomy_policy_version_id),
                            fixture.strategy_version_ref,
                            int(getattr(fixture, "max_model_steps", 12)),
                            int(getattr(fixture, "max_tokens", 10_000)),
                        ]
                    ),
                ),
            )

    def active_approved_fixture(self) -> Row | None:
        with self._connect() as connection, connection.cursor() as cursor:
            cursor.execute(
                """
                SELECT d.deployment_id, ds.data_source_instance_id,
                       ds.capability_snapshot_id, av.asset_bundle_version_id,
                       ap.autonomy_policy_version_id, av.strategy_version_ref
                FROM invst_core.deployment d
                JOIN LATERAL (
                    SELECT * FROM invst_asset.data_source_instance
                    WHERE deployment_id = d.deployment_id AND status = 'ACTIVE'
                    ORDER BY data_source_instance_id LIMIT 1
                ) ds ON true
                JOIN LATERAL (
                    SELECT * FROM invst_asset.approved_asset_bundle_version
                    WHERE deployment_id = d.deployment_id AND status = 'APPROVED'
                    ORDER BY approved_at DESC LIMIT 1
                ) av ON true
                JOIN LATERAL (
                    SELECT * FROM invst_agent.autonomy_policy_version
                    WHERE deployment_id = d.deployment_id AND status = 'ACTIVE'
                    ORDER BY created_at DESC LIMIT 1
                ) ap ON true
                WHERE d.status = 'ACTIVE'
                LIMIT 1
                """
            )
            return cursor.fetchone()

    def bootstrap_approved_case(
        self,
        *,
        deployment_id: UUID,
        main_thread_id: str,
        request: StartAlertTracingRequest,
    ) -> StartAlertTracingResult:
        request_digest = canonical_digest(request.model_dump(mode="json"))
        with self._connect() as connection, connection.cursor() as cursor:
            cursor.execute(
                """
                SELECT c.case_id, d.task_id, d.runtime_status, d.request_digest
                FROM invst_core.case_record c
                JOIN invst_agent.agent_dispatch d USING (case_id)
                WHERE c.deployment_id = %s
                  AND c.alert_source_instance_id = %s
                  AND c.alert_external_ref = %s
                FOR UPDATE OF c, d
                """,
                (deployment_id, request.alert_source_instance_id, request.alert_external_ref),
            )
            existing = cursor.fetchone()
            if existing:
                if existing["request_digest"] != request_digest:
                    raise DomainFailure(
                        ErrorScope.ACTION_LOCAL,
                        "IDEMPOTENCY_MISMATCH",
                        "Alert already exists with different start inputs",
                    )
                return StartAlertTracingResult(
                    task_id=existing["task_id"],
                    case_id=existing["case_id"],
                    status=existing["runtime_status"],
                )
            cursor.execute(
                """
                SELECT ds.capability_snapshot_id
                FROM invst_asset.data_source_instance ds
                WHERE ds.data_source_instance_id = %s
                  AND ds.deployment_id = %s AND ds.status = 'ACTIVE'
                """,
                (request.alert_source_instance_id, deployment_id),
            )
            data_source = cursor.fetchone()
            if data_source is None:
                raise DomainFailure(
                    ErrorScope.CASE_SCOPED,
                    "DISPATCH_DENIED",
                    "Data source is outside the deployment scope",
                )
            cursor.execute(
                """
                SELECT asset_bundle_version_id
                FROM invst_asset.approved_asset_bundle_version
                WHERE deployment_id = %s AND status = 'APPROVED'
                ORDER BY approved_at DESC LIMIT 1
                """,
                (deployment_id,),
            )
            asset = cursor.fetchone()
            cursor.execute(
                """
                SELECT autonomy_policy_version_id
                FROM invst_agent.autonomy_policy_version
                WHERE deployment_id = %s AND status = 'ACTIVE'
                ORDER BY created_at DESC LIMIT 1
                """,
                (deployment_id,),
            )
            policy = cursor.fetchone()
            if policy is None:
                raise DomainFailure(
                    ErrorScope.CASE_SCOPED,
                    "AUTONOMY_POLICY_MISSING",
                    "Autonomy policy is unavailable",
                )
            candidate = None
            if asset is None:
                cursor.execute(
                    """
                    SELECT * FROM invst_asset.candidate_working_copy
                    WHERE deployment_id = %s AND data_source_instance_id = %s
                      AND status = 'ACTIVE'
                    FOR UPDATE
                    """,
                    (deployment_id, request.alert_source_instance_id),
                )
                candidate = cursor.fetchone()
                if candidate is None:
                    candidate_id = new_uuid7()
                    combination = {
                        "capability_snapshot_ref": str(data_source["capability_snapshot_id"])
                    }
                    candidate_digest = canonical_digest(
                        {"adapter": {}, "strategy": {}, "combination": combination}
                    )
                    cursor.execute(
                        """
                        INSERT INTO invst_asset.candidate_working_copy
                            (candidate_id, deployment_id, data_source_instance_id,
                             capability_snapshot_id, adapter_json, strategy_json,
                             combination_json, content_digest, updated_at,
                             updated_by_invocation_id, status)
                        VALUES (%s, %s, %s, %s, '{}', '{}', %s, %s, now(), %s, 'ACTIVE')
                        RETURNING *
                        """,
                        (
                            candidate_id,
                            deployment_id,
                            request.alert_source_instance_id,
                            data_source["capability_snapshot_id"],
                            Jsonb(combination),
                            candidate_digest,
                            new_uuid7(),
                        ),
                    )
                    candidate = cursor.fetchone()

            case_id, dispatch_id, task_id = new_uuid7(), new_uuid7(), new_uuid7()
            thread_id, commit_id, event_id = new_uuid7(), new_uuid7(), new_uuid7()
            tree_document = initial_investigation_tree(case_id, request).model_dump(mode="json")
            change_digest = canonical_digest(tree_document)
            empty_digest = canonical_digest([])
            cursor.execute(
                """
                INSERT INTO invst_core.case_record
                    (case_id, deployment_id, alert_external_ref, alert_source_instance_id,
                     asset_mode, asset_bundle_version_id, candidate_id,
                     initial_capability_snapshot_id,
                     autonomy_policy_version_id, allowed_time_start, allowed_time_end,
                     lifecycle_status, sop_phase, state_version, external_action_status,
                     current_commit_seq)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s,
                        'CREATED', %s, 0, 'NOT_REQUIRED', 0)
                """,
                (
                    case_id,
                    deployment_id,
                    request.alert_external_ref,
                    request.alert_source_instance_id,
                    "APPROVED" if asset is not None else "CANDIDATE",
                    asset["asset_bundle_version_id"] if asset is not None else None,
                    candidate["candidate_id"] if candidate is not None else None,
                    data_source["capability_snapshot_id"],
                    policy["autonomy_policy_version_id"],
                    request.allowed_time_start,
                    request.allowed_time_end,
                    "BOOTSTRAP" if asset is not None else "ADAPTING",
                ),
            )
            cursor.execute(
                """
                INSERT INTO invst_agent.agent_dispatch
                    (dispatch_id, deployment_id, case_id, task_id, main_thread_id,
                     subagent_thread_id, subagent_graph_id, start_effect_key,
                     request_digest, runtime_status)
                VALUES (%s, %s, %s, %s, %s, %s, 'alert-tracing-v1', %s, %s, 'QUEUED')
                """,
                (
                    dispatch_id,
                    deployment_id,
                    case_id,
                    task_id,
                    main_thread_id,
                    thread_id,
                    canonical_digest(
                        [
                            deployment_id,
                            request.alert_source_instance_id,
                            request.alert_external_ref,
                        ]
                    ),
                    request_digest,
                ),
            )
            cursor.execute(
                """
                INSERT INTO invst_core.case_commit
                    (commit_id, case_id, commit_seq, tree_version, graph_version,
                     change_set_digest, action_set_digest, effect_key)
                VALUES (%s, %s, 0, 0, 0, %s, %s, %s)
                """,
                (commit_id, case_id, change_digest, empty_digest, f"bootstrap:{case_id}"),
            )
            cursor.execute(
                "UPDATE invst_core.case_record SET current_commit_id = %s WHERE case_id = %s",
                (commit_id, case_id),
            )
            cursor.execute(
                """
                INSERT INTO invst_core.investigation_tree_version
                    (case_id, tree_version, commit_id, commit_seq, tree_document, document_digest)
                VALUES (%s, 0, %s, 0, %s, %s)
                """,
                (case_id, commit_id, Jsonb(tree_document), change_digest),
            )
            cursor.execute(
                """
                INSERT INTO invst_core.evidence_graph_version
                    (case_id, graph_version, commit_id, commit_seq,
                     entity_count, relation_count, fact_count, digest)
                VALUES (%s, 0, %s, 0, 0, 0, 0, %s)
                """,
                (case_id, commit_id, empty_digest),
            )
            cursor.execute(
                """
                INSERT INTO invst_core.external_claim
                    (external_claim_id, case_id, claim_type, source_ref,
                     first_commit_id, claim_payload)
                VALUES (%s, %s, 'ALERT', %s, %s, %s)
                """,
                (
                    new_uuid7(),
                    case_id,
                    request.alert_external_ref,
                    commit_id,
                    Jsonb(
                        {
                            "initial_entities": [
                                item.model_dump(mode="json") for item in request.initial_entities
                            ]
                        }
                    ),
                ),
            )
            cursor.execute(
                """
                INSERT INTO invst_agent.wakeup_event
                    (event_id, case_id, dispatch_id, kind, source_ref,
                     source_state_version, dedupe_key, state, max_attempts)
                VALUES (%s, %s, %s, 'CASE_STARTED', %s, 0, %s, 'PENDING', 5)
                """,
                (
                    event_id,
                    case_id,
                    dispatch_id,
                    request.alert_external_ref,
                    f"{case_id}:CASE_STARTED:0",
                ),
            )
            return StartAlertTracingResult(task_id=task_id, case_id=case_id, status="QUEUED")

    def _status_from_joined(self, row: Row) -> TaskStatus:
        return TaskStatus(
            task_id=row["task_id"],
            case_id=row["case_id"],
            runtime_status=row["runtime_status"],
            lifecycle_status=row["lifecycle_status"],
            phase=row["sop_phase"],
            investigation_result=row["investigation_result"],
            external_action_status=row["external_action_status"],
            state_version=row["state_version"],
            waiting_reason=row["waiting_reason"],
            progress_summary=f"phase={row['sop_phase']}; commit={row['current_commit_seq']}",
            report_available=row["report_available"],
        )

    def task_status(self, task_id: UUID) -> TaskStatus:
        with self._connect() as connection, connection.cursor() as cursor:
            cursor.execute(
                """
                SELECT d.task_id, d.runtime_status, c.*,
                       EXISTS (SELECT 1 FROM invst_core.case_report r WHERE r.case_id = c.case_id)
                           AS report_available
                FROM invst_agent.agent_dispatch d
                JOIN invst_core.case_record c USING (case_id)
                WHERE d.task_id = %s
                """,
                (task_id,),
            )
            row = cursor.fetchone()
            if row is None:
                raise DomainFailure(
                    ErrorScope.ACTION_LOCAL,
                    "TASK_NOT_FOUND",
                    "Alert tracing task does not exist",
                )
            return self._status_from_joined(row)

    def task_status_for_case(self, case_id: UUID) -> TaskStatus:
        with self._connect() as connection, connection.cursor() as cursor:
            cursor.execute(
                "SELECT task_id FROM invst_agent.agent_dispatch WHERE case_id = %s",
                (case_id,),
            )
            row = cursor.fetchone()
            if row is None:
                raise DomainFailure(
                    ErrorScope.SYSTEM_CONSISTENCY,
                    "DISPATCH_MISSING",
                    "Case has no dispatch mapping",
                )
            return self.task_status(row["task_id"])

    def list_tasks(self) -> TaskListResult:
        with self._connect() as connection, connection.cursor() as cursor:
            cursor.execute(
                """
                SELECT d.task_id, d.runtime_status, c.*,
                       EXISTS (SELECT 1 FROM invst_core.case_report r WHERE r.case_id = c.case_id)
                           AS report_available
                FROM invst_agent.agent_dispatch d
                JOIN invst_core.case_record c USING (case_id)
                ORDER BY d.created_at LIMIT 100
                """
            )
            return TaskListResult(
                items=[self._status_from_joined(row) for row in cursor.fetchall()]
            )

    def report(self, task_id: UUID) -> AlertTracingReport | None:
        with self._connect() as connection, connection.cursor() as cursor:
            cursor.execute(
                """
                SELECT r.report_json
                FROM invst_core.case_report r
                JOIN invst_agent.agent_dispatch d USING (case_id)
                WHERE d.task_id = %s
                """,
                (task_id,),
            )
            row = cursor.fetchone()
            return AlertTracingReport.model_validate(row["report_json"]) if row else None

    def case_snapshot(self, case_id: UUID) -> Row:
        with self._connect() as connection, connection.cursor() as cursor:
            cursor.execute(
                """
                SELECT c.*, cw.content_digest AS candidate_digest
                FROM invst_core.case_record c
                LEFT JOIN invst_asset.candidate_working_copy cw
                  ON cw.candidate_id = c.candidate_id
                WHERE c.case_id = %s
                """,
                (case_id,),
            )
            row = cursor.fetchone()
            if row is None:
                raise KeyError(case_id)
            return row

    def begin_planning(self, activation_id: UUID) -> Row:
        with self._connect() as connection, connection.cursor() as cursor:
            cursor.execute(
                """
                SELECT a.*, c.*
                FROM invst_agent.agent_activation a
                JOIN invst_core.case_record c USING (case_id)
                WHERE a.activation_id = %s
                FOR UPDATE OF a, c
                """,
                (activation_id,),
            )
            state = cursor.fetchone()
            if state is None:
                raise KeyError(activation_id)
            if state["sop_phase"] == "PLANNING":
                return state
            if state["sop_phase"] != "BOOTSTRAP":
                raise DomainFailure(
                    ErrorScope.ACTION_LOCAL,
                    "BOOTSTRAP_PHASE_MISMATCH",
                    "Approved demo case can enter planning only from BOOTSTRAP",
                )
            next_version = int(state["state_version"]) + 1
            cursor.execute(
                """
                UPDATE invst_core.case_record
                SET lifecycle_status = 'RUNNING', sop_phase = 'PLANNING',
                    state_version = %s
                WHERE case_id = %s AND state_version = %s
                RETURNING *
                """,
                (next_version, state["case_id"], state["state_version"]),
            )
            updated = cursor.fetchone()
            if updated is None:
                raise DomainFailure(
                    ErrorScope.ACTION_LOCAL,
                    "STALE_STATE",
                    "Case changed during bootstrap transition",
                )
            return updated

    def committed_round_count(self, case_id: UUID) -> int:
        with self._connect() as connection, connection.cursor() as cursor:
            cursor.execute(
                """
                SELECT count(*) AS count FROM invst_core.round_record
                WHERE case_id = %s AND state = 'COMMITTED'
                """,
                (case_id,),
            )
            return int(cursor.fetchone()["count"])

    def yield_activation_for_retry(self, activation_id: UUID, *, error_code: str) -> Row:
        with self._connect() as connection, connection.cursor() as cursor:
            cursor.execute(
                """
                SELECT a.*, c.state_version, c.sop_phase, c.current_commit_id
                FROM invst_agent.agent_activation a
                JOIN invst_core.case_record c USING (case_id)
                WHERE a.activation_id = %s
                FOR UPDATE OF a, c
                """,
                (activation_id,),
            )
            state = cursor.fetchone()
            if state is None:
                raise KeyError(activation_id)
            if state["state"] not in {"RUNNING", "LEASED"}:
                return state
            self._settle_activation_reservations_sql(
                cursor,
                activation=state,
                actual_by_resource={"TOKENS": 0, "WALL_TIME_MS": 0},
                outcome="retry",
            )
            self._finish_activation_sql(
                cursor,
                activation_id,
                state,
                "YIELDED",
                "MODEL_STOPPED",
            )
            cursor.execute(
                """
                UPDATE invst_agent.agent_activation
                SET error_scope = 'ATTEMPT_LOCAL', error_code = %s
                WHERE activation_id = %s
                """,
                (error_code, activation_id),
            )
            cursor.execute(
                """
                UPDATE invst_agent.agent_dispatch
                SET runtime_status = 'WAITING' WHERE dispatch_id = %s
                """,
                (state["dispatch_id"],),
            )
            return self._enqueue_wakeup_sql(
                cursor,
                event_id=new_uuid7(),
                case_id=state["case_id"],
                dispatch_id=state["dispatch_id"],
                kind="RETRY",
                source_ref=str(activation_id),
                source_state_version=int(state["state_version"]),
                dedupe_key=f"{state['case_id']}:MODEL_RETRY:{activation_id}",
            )

    def fail_activation(self, activation_id: UUID, *, error_code: str) -> None:
        with self._connect() as connection, connection.cursor() as cursor:
            cursor.execute(
                """
                SELECT a.*, c.state_version, c.sop_phase, c.current_commit_id
                FROM invst_agent.agent_activation a
                JOIN invst_core.case_record c USING (case_id)
                WHERE a.activation_id = %s
                FOR UPDATE OF a, c
                """,
                (activation_id,),
            )
            state = cursor.fetchone()
            if state is None:
                raise KeyError(activation_id)
            if state["state"] not in {"RUNNING", "LEASED"}:
                return
            self._settle_activation_reservations_sql(
                cursor,
                activation=state,
                actual_by_resource={"TOKENS": 0, "WALL_TIME_MS": 0},
                outcome="failed",
            )
            next_version = int(state["state_version"]) + 1
            cursor.execute(
                """
                UPDATE invst_core.case_record
                SET lifecycle_status = 'TERMINAL', sop_phase = 'TERMINAL',
                    investigation_result = 'BLOCKED', state_version = %s,
                    block_scope = 'CASE_SCOPED', terminal_reason_code = %s,
                    terminal_at = now(), waiting_reason = NULL, waiting_ref = NULL
                WHERE case_id = %s AND state_version = %s
                RETURNING *
                """,
                (next_version, error_code, state["case_id"], state["state_version"]),
            )
            terminal = cursor.fetchone()
            if terminal is None:
                raise DomainFailure(
                    ErrorScope.SYSTEM_CONSISTENCY,
                    "ACTIVATION_FAILURE_STATE_RACE",
                    "Non-retryable activation failure could not close the case",
                )
            self._finish_activation_sql(cursor, activation_id, terminal, "FAILED", None)
            cursor.execute(
                """
                UPDATE invst_agent.agent_activation
                SET error_scope = 'CASE_SCOPED', error_code = %s,
                    usage_json = %s
                WHERE activation_id = %s
                """,
                (
                    error_code,
                    Jsonb(
                        {
                            "input_tokens": 0,
                            "output_tokens": 0,
                            "total_tokens": 0,
                            "wall_time_ms": 0,
                        }
                    ),
                    activation_id,
                ),
            )
            cursor.execute(
                """
                UPDATE invst_agent.agent_dispatch
                SET runtime_status = 'FAILED', terminal_at = now()
                WHERE dispatch_id = %s
                """,
                (state["dispatch_id"],),
            )

    def request_conclusion(
        self,
        activation_id: UUID,
        *,
        expected_state_version: int,
        minimum_rounds: int,
    ) -> Row:
        with self._connect() as connection, connection.cursor() as cursor:
            cursor.execute(
                """
                SELECT a.*, c.state_version, c.sop_phase, c.current_commit_id
                FROM invst_agent.agent_activation a
                JOIN invst_core.case_record c USING (case_id)
                WHERE a.activation_id = %s
                FOR UPDATE OF a, c
                """,
                (activation_id,),
            )
            state = cursor.fetchone()
            if state is None:
                raise KeyError(activation_id)
            if state["state_version"] != expected_state_version:
                raise DomainFailure(
                    ErrorScope.ACTION_LOCAL,
                    "STALE_STATE",
                    "Canonical case version changed before conclusion request",
                )
            if state["sop_phase"] != "PLANNING":
                raise DomainFailure(
                    ErrorScope.ACTION_LOCAL,
                    "PHASE_MISMATCH",
                    "Conclusion can be requested only from PLANNING",
                )
            cursor.execute(
                """
                SELECT count(*) AS count FROM invst_core.round_record
                WHERE case_id = %s AND state = 'COMMITTED'
                """,
                (state["case_id"],),
            )
            completed = int(cursor.fetchone()["count"])
            if completed < minimum_rounds:
                raise DomainFailure(
                    ErrorScope.ACTION_LOCAL,
                    "MINIMUM_EVIDENCE_ROUNDS_NOT_MET",
                    f"At least {minimum_rounds} committed evidence rounds are required",
                )
            next_version = int(state["state_version"]) + 1
            cursor.execute(
                """
                UPDATE invst_core.case_record
                SET sop_phase = 'CONCLUDING', state_version = %s
                WHERE case_id = %s AND state_version = %s
                RETURNING *
                """,
                (next_version, state["case_id"], state["state_version"]),
            )
            updated = cursor.fetchone()
            if updated is None:
                raise DomainFailure(
                    ErrorScope.ACTION_LOCAL,
                    "STALE_STATE",
                    "Case changed during conclusion request",
                )
            effect_key = f"request-conclusion:{state['case_id']}:{state['current_commit_id']}"
            self._insert_sop_decision_sql(
                cursor,
                activation=state,
                semantic_action="REQUEST_CONCLUSION",
                output_state_version=next_version,
                effect_key=effect_key,
                effect_refs=[str(state["current_commit_id"])],
            )
            return updated

    def active_activation_count(self, case_id: UUID) -> int:
        with self._connect() as connection, connection.cursor() as cursor:
            cursor.execute(
                """
                SELECT count(*) AS count FROM invst_agent.agent_activation
                WHERE case_id = %s AND state IN ('LEASED', 'RUNNING')
                """,
                (case_id,),
            )
            return int(cursor.fetchone()["count"])

    def claim_next_wakeup(self, owner: str, *, case_id: UUID | None = None) -> Row | None:
        now = datetime.now(UTC)
        with self._connect() as connection, connection.cursor() as cursor:
            cursor.execute(
                """
                SELECT w.*, d.subagent_thread_id, d.task_id
                FROM invst_agent.wakeup_event w
                JOIN invst_agent.agent_dispatch d USING (dispatch_id)
                WHERE w.state = 'PENDING'
                  AND (%s::uuid IS NULL OR w.case_id = %s::uuid)
                  AND NOT EXISTS (
                      SELECT 1 FROM invst_agent.agent_activation a
                      WHERE a.case_id = w.case_id AND a.state IN ('LEASED', 'RUNNING')
                  )
                ORDER BY w.created_at
                FOR UPDATE OF w SKIP LOCKED
                LIMIT 1
                """,
                (case_id, case_id),
            )
            event = cursor.fetchone()
            if event is None:
                return None
            cursor.execute(
                """
                SELECT c.*, policy.max_model_steps, policy.max_tool_calls,
                       policy.max_tokens, policy.max_wall_time_ms
                FROM invst_core.case_record c
                JOIN invst_agent.autonomy_policy_version policy
                  USING (autonomy_policy_version_id)
                WHERE c.case_id = %s FOR UPDATE OF c
                """,
                (event["case_id"],),
            )
            case = cursor.fetchone()
            activation_id = new_uuid7()
            lease_token = str(new_uuid7())
            activation_budget = {
                "model_steps": int(case["max_model_steps"]),
                "tool_calls": int(case["max_tool_calls"]),
                "tokens": int(case["max_tokens"]),
                "wall_time_ms": int(case["max_wall_time_ms"]),
                "case_tokens": self._case_token_limit,
                "case_wall_time_ms": self._case_wall_time_ms_limit,
                "deployment_tokens": self._deployment_token_limit,
                "deployment_wall_time_ms": self._deployment_wall_time_ms_limit,
                "token_budget_enforced": self._enforce_token_budget,
            }
            activation_reservations: list[dict[str, Any]] = []
            budget_resources = [
                (
                    "WALL_TIME_MS",
                    activation_budget["wall_time_ms"],
                    activation_budget["case_wall_time_ms"],
                    activation_budget["deployment_wall_time_ms"],
                )
            ]
            if self._enforce_token_budget:
                budget_resources.insert(
                    0,
                    (
                        "TOKENS",
                        activation_budget["tokens"],
                        activation_budget["case_tokens"],
                        activation_budget["deployment_tokens"],
                    ),
                )
            for resource, amount, case_limit, deployment_limit in budget_resources:
                for scope_type, scope_ref, limit in (
                    ("DEPLOYMENT", UUID(str(case["deployment_id"])), deployment_limit),
                    ("CASE", UUID(str(case["case_id"])), case_limit),
                    ("ACTIVATION", activation_id, amount),
                ):
                    reservation_id = self._reserve_budget_sql(
                        cursor,
                        scope_type=scope_type,
                        scope_ref=scope_ref,
                        resource=resource,
                        limit=limit,
                        amount=amount,
                        effect_key=(f"activation:{activation_id}:{scope_type}:{resource}:reserve"),
                    )
                    activation_reservations.append(
                        {
                            "scope_type": scope_type,
                            "scope_ref": str(scope_ref),
                            "resource": resource,
                            "reservation_id": str(reservation_id),
                            "amount": amount,
                        }
                    )
            activation_budget["reservation_refs"] = activation_reservations
            cursor.execute(
                """
                INSERT INTO invst_agent.agent_activation
                    (activation_id, dispatch_id, case_id, subagent_thread_id,
                     trigger_event_id, input_state_version, input_phase, state,
                     lease_owner, lease_token, lease_expires_at, budget_json,
                     usage_json, started_at)
                VALUES (%s, %s, %s, %s, %s, %s, %s, 'RUNNING',
                        %s, %s, %s, %s, %s, %s)
                """,
                (
                    activation_id,
                    event["dispatch_id"],
                    event["case_id"],
                    event["subagent_thread_id"],
                    event["event_id"],
                    case["state_version"],
                    case["sop_phase"],
                    owner,
                    lease_token,
                    now + timedelta(seconds=180),
                    Jsonb(activation_budget),
                    Jsonb({}),
                    now,
                ),
            )
            cursor.execute(
                """
                UPDATE invst_agent.wakeup_event
                SET state = 'CONSUMED', attempts = attempts + 1, consumed_at = %s
                WHERE event_id = %s
                """,
                (now, event["event_id"]),
            )
            cursor.execute(
                """
                UPDATE invst_agent.agent_dispatch
                SET runtime_status = 'RUNNING', last_wakeup_at = %s
                WHERE dispatch_id = %s
                """,
                (now, event["dispatch_id"]),
            )
            return {
                "activation_id": activation_id,
                "dispatch_id": event["dispatch_id"],
                "case_id": event["case_id"],
                "subagent_thread_id": event["subagent_thread_id"],
                "task_id": event["task_id"],
                "trigger_event_id": event["event_id"],
                "input_state_version": case["state_version"],
                "input_phase": case["sop_phase"],
                "state": "RUNNING",
            }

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
        with self._connect() as connection, connection.cursor() as cursor:
            cursor.execute(
                """
                SELECT a.*, c.current_commit_id, c.state_version, c.sop_phase, c.case_id,
                       c.deployment_id, c.asset_mode, c.asset_bundle_version_id,
                       c.candidate_id, c.initial_capability_snapshot_id,
                       candidate.content_digest AS candidate_digest
                FROM invst_agent.agent_activation a
                JOIN invst_core.case_record c USING (case_id)
                LEFT JOIN invst_asset.candidate_working_copy candidate
                  ON candidate.candidate_id = c.candidate_id
                WHERE a.activation_id = %s
                FOR UPDATE OF a, c
                """,
                (activation_id,),
            )
            state = cursor.fetchone()
            effect_key = f"plan:{state['case_id']}:{state['current_commit_id']}"
            cursor.execute(
                "SELECT * FROM invst_query.query_action WHERE logical_idempotency_key = %s",
                (effect_key,),
            )
            existing = cursor.fetchone()
            if existing:
                return existing
            expected_version = (
                state["input_state_version"]
                if expected_state_version is None
                else expected_state_version
            )
            if state["state_version"] != expected_version:
                self._finish_activation_sql(
                    cursor, activation_id, state, "SUPERSEDED", "STALE_STATE"
                )
                raise DomainFailure(
                    ErrorScope.ACTION_LOCAL,
                    "STALE_STATE",
                    "Canonical case version changed",
                )
            round_id, action_id = new_uuid7(), new_uuid7()
            action_set_digest = canonical_digest([action_id])
            cursor.execute(
                """
                SELECT COALESCE(max(round_no), 0) + 1 AS next_round_no
                FROM invst_core.round_record WHERE case_id = %s
                """,
                (state["case_id"],),
            )
            round_no = int(cursor.fetchone()["next_round_no"])
            cursor.execute(
                """
                INSERT INTO invst_core.round_record
                    (round_id, case_id, round_no, input_commit_id, state, action_set_digest)
                VALUES (%s, %s, %s, %s, 'ACTIONS_PENDING', %s)
                """,
                (
                    round_id,
                    state["case_id"],
                    round_no,
                    state["current_commit_id"],
                    action_set_digest,
                ),
            )
            intent_id = None
            compile_id = None
            if planning_output is not None and planning_output.get("intents"):
                intent = dict(planning_output["intents"][0])
                intent_id = (
                    UUID(str(query_plan["intent_ref"]))
                    if query_plan.get("intent_ref") is not None
                    else new_uuid7()
                )
                compile_id = new_uuid7()
                cursor.execute(
                    """
                    INSERT INTO invst_query.investigation_intent
                        (intent_id, case_id, round_id, client_ref, gap_ref,
                         parent_intent_id, refinement_index, model_invocation_id,
                         intent_json, intent_digest, status)
                    VALUES (%s, %s, %s, %s, %s, %s, 0, %s, %s, %s, 'COMPILED')
                    """,
                    (
                        intent_id,
                        state["case_id"],
                        round_id,
                        str(intent["client_ref"]),
                        UUID(str(intent["gap_ref"])),
                        intent.get("narrowing_parent_intent_ref"),
                        model_invocation_id,
                        Jsonb(intent),
                        canonical_digest(intent),
                    ),
                )
                cursor.execute(
                    """
                    INSERT INTO invst_query.intent_compile_record
                        (compile_id, intent_id, attempt_index,
                         asset_version_or_candidate_digest, capability_snapshot_id,
                         budget_view_digest, result_kind, query_plan_json,
                         feedback_json, result_digest, effect_key)
                    VALUES (%s, %s, 1, %s, %s, %s, 'COMPILED', %s, NULL, %s, %s)
                    """,
                    (
                        compile_id,
                        intent_id,
                        (
                            str(state["asset_bundle_version_id"])
                            if state["asset_mode"] == "APPROVED"
                            else str(state["candidate_digest"])
                        ),
                        state["initial_capability_snapshot_id"],
                        canonical_digest(
                            {
                                "estimated_usage": query_plan.get("estimated_usage", {}),
                                "limits": dict(budget_limits or {}),
                            }
                        ),
                        Jsonb(dict(query_plan)),
                        canonical_digest(query_plan),
                        f"compile:{intent_id}:1",
                    ),
                )
            budget_refs = self._reserve_action_budgets_sql(
                cursor,
                state=state,
                round_id=round_id,
                action_id=action_id,
                query_plan=query_plan,
                limits=budget_limits,
            )
            cursor.execute(
                """
                INSERT INTO invst_query.query_action
                    (action_id, case_id, round_id, logical_idempotency_key,
                     query_plan_json, plan_digest, schema_fingerprint,
                     state, attempt_count, max_attempts, intent_id, compile_id,
                     budget_reservation_refs_json)
                VALUES (%s, %s, %s, %s, %s, %s, %s, 'READY', 0, 3, %s, %s, %s)
                RETURNING *
                """,
                (
                    action_id,
                    state["case_id"],
                    round_id,
                    effect_key,
                    Jsonb(dict(query_plan)),
                    canonical_digest(query_plan),
                    query_plan["schema_fingerprint"],
                    intent_id,
                    compile_id,
                    Jsonb(budget_refs),
                ),
            )
            action = cursor.fetchone()
            next_version = state["state_version"] + 1
            cursor.execute(
                """
                UPDATE invst_core.case_record
                SET lifecycle_status = 'WAITING_EXTERNAL', sop_phase = 'QUERYING',
                    state_version = %s, waiting_reason = 'WAITING_EXTERNAL', waiting_ref = %s
                WHERE case_id = %s AND state_version = %s
                """,
                (next_version, str(round_id), state["case_id"], state["state_version"]),
            )
            if cursor.rowcount != 1:
                raise DomainFailure(
                    ErrorScope.ACTION_LOCAL,
                    "STALE_STATE",
                    "Canonical case version changed",
                )
            self._insert_sop_decision_sql(
                cursor,
                activation=state,
                semantic_action="SUBMIT_INVESTIGATION_INTENTS",
                output_state_version=next_version,
                effect_key=effect_key,
                effect_refs=[str(round_id), str(action_id)],
            )
            completed = {**state, "state_version": next_version, "sop_phase": "QUERYING"}
            self._finish_activation_sql(
                cursor, activation_id, completed, "YIELDED", "WAITING_EXTERNAL"
            )
            cursor.execute(
                """
                UPDATE invst_agent.agent_dispatch
                SET runtime_status = 'WAITING' WHERE dispatch_id = %s
                """,
                (state["dispatch_id"],),
            )
            return action

    def claim_next_action(self, owner: str, *, case_id: UUID | None = None) -> Row | None:
        now = datetime.now(UTC)
        with self._connect() as connection, connection.cursor() as cursor:
            cursor.execute(
                """
                SELECT * FROM invst_query.query_action
                WHERE (state = 'READY' OR (state = 'LEASED' AND lease_expires_at <= %s))
                  AND (%s::uuid IS NULL OR case_id = %s::uuid)
                  AND attempt_count < max_attempts
                ORDER BY created_at
                FOR UPDATE SKIP LOCKED LIMIT 1
                """,
                (now, case_id, case_id),
            )
            action = cursor.fetchone()
            if action is None:
                return None
            if action["state"] == "LEASED":
                cursor.execute(
                    """
                    UPDATE invst_query.query_attempt
                    SET state = 'UNKNOWN', call_finished_at = %s,
                        error_scope = 'ATTEMPT_LOCAL', error_code = 'LEASE_EXPIRED'
                    WHERE action_id = %s AND state = 'CALLING'
                    """,
                    (now, action["action_id"]),
                )
            attempt_id, lease_token = new_uuid7(), str(new_uuid7())
            attempt_no = action["attempt_count"] + 1
            cursor.execute(
                """
                UPDATE invst_query.query_action
                SET state = 'LEASED', lease_owner = %s, lease_token = %s,
                    lease_expires_at = %s, attempt_count = %s
                WHERE action_id = %s
                """,
                (
                    owner,
                    lease_token,
                    now + timedelta(seconds=self._lease_seconds),
                    attempt_no,
                    action["action_id"],
                ),
            )
            cursor.execute(
                """
                INSERT INTO invst_query.query_attempt
                    (attempt_id, action_id, attempt_no, lease_token, state,
                     call_started_at, actual_calls)
                VALUES (%s, %s, %s, %s, 'CALLING', %s, 1)
                """,
                (attempt_id, action["action_id"], attempt_no, lease_token, now),
            )
            return {**action, "state": "LEASED", "attempt_id": attempt_id}

    def complete_action(
        self,
        *,
        attempt_id: UUID,
        object_metadata: Mapping[str, Any],
        record_index: Sequence[Mapping[str, Any]],
        actual_usage: Mapping[str, int] | None = None,
    ) -> Row:
        with self._connect() as connection, connection.cursor() as cursor:
            cursor.execute(
                """
                SELECT qa.*, qat.lease_token, qat.attempt_no,
                       c.deployment_id, c.alert_source_instance_id, c.state_version,
                       c.asset_mode, av.version AS approved_asset_version,
                       cw.content_digest AS candidate_digest,
                       d.dispatch_id
                FROM invst_query.query_attempt qat
                JOIN invst_query.query_action qa USING (action_id)
                JOIN invst_core.case_record c USING (case_id)
                LEFT JOIN invst_asset.approved_asset_bundle_version av
                  ON av.asset_bundle_version_id = c.asset_bundle_version_id
                LEFT JOIN invst_asset.candidate_working_copy cw
                  ON cw.candidate_id = c.candidate_id
                JOIN invst_agent.agent_dispatch d USING (case_id)
                WHERE qat.attempt_id = %s
                FOR UPDATE OF qat, qa, c
                """,
                (attempt_id,),
            )
            action = cursor.fetchone()
            receipt_id, raw_object_id = new_uuid7(), new_uuid7()
            now = datetime.now(UTC)
            cursor.execute(
                """
                INSERT INTO invst_query.raw_object_metadata
                    (raw_object_id, deployment_id, data_source_instance_id, case_id,
                     attempt_id, internal_object_locator, ciphertext_sha256,
                     plaintext_sha256, size_bytes, media_type, wrapped_dek,
                     kek_ref, encryption_algorithm, status, stored_at)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s,
                        'application/json', %s, %s, %s, 'STORED', %s)
                """,
                (
                    raw_object_id,
                    action["deployment_id"],
                    action["alert_source_instance_id"],
                    action["case_id"],
                    attempt_id,
                    object_metadata["internal_object_locator"],
                    object_metadata["ciphertext_sha256"],
                    object_metadata["plaintext_sha256"],
                    object_metadata["size_bytes"],
                    object_metadata["wrapped_dek"],
                    object_metadata["kek_ref"],
                    object_metadata["encryption_algorithm"],
                    now,
                ),
            )
            cursor.execute(
                """
                INSERT INTO invst_query.receipt
                    (receipt_id, attempt_id, raw_object_id, case_id, content_sha256,
                     schema_fingerprint, collection_scope_json, record_count,
                     byte_count, record_index_json, asset_source_mode,
                     asset_version_or_candidate_digest, validation_status)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, 'VALID')
                """,
                (
                    receipt_id,
                    attempt_id,
                    raw_object_id,
                    action["case_id"],
                    object_metadata["plaintext_sha256"],
                    object_metadata["schema_fingerprint"],
                    Jsonb(action["query_plan_json"]["collection_scope"]),
                    len(record_index),
                    object_metadata["size_bytes"],
                    Jsonb([dict(item) for item in record_index]),
                    action["asset_mode"],
                    (
                        action["approved_asset_version"]
                        if action["asset_mode"] == "APPROVED"
                        else action["candidate_digest"]
                    ),
                ),
            )
            cursor.execute(
                """
                INSERT INTO invst_query.raw_ingest_journal
                    (journal_id, attempt_id, deployment_id, case_id,
                     object_key_digest, internal_recovery_json, state, updated_at)
                VALUES (%s, %s, %s, %s, %s, %s, 'RECEIPT_LINKED', %s)
                ON CONFLICT (attempt_id) DO UPDATE
                SET internal_recovery_json = EXCLUDED.internal_recovery_json,
                    state = 'RECEIPT_LINKED', updated_at = EXCLUDED.updated_at
                """,
                (
                    new_uuid7(),
                    attempt_id,
                    action["deployment_id"],
                    action["case_id"],
                    canonical_digest(object_metadata["internal_object_locator"]),
                    Jsonb(
                        {
                            "raw_object_id": str(raw_object_id),
                            "receipt_id": str(receipt_id),
                        }
                    ),
                    now,
                ),
            )
            cursor.execute(
                """
                UPDATE invst_query.query_action
                SET state = 'SUCCEEDED', canonical_receipt_id = %s,
                    lease_owner = NULL, lease_token = NULL, lease_expires_at = NULL
                WHERE action_id = %s AND canonical_receipt_id IS NULL
                RETURNING action_id
                """,
                (receipt_id, action["action_id"]),
            )
            canonical_success = cursor.fetchone() is not None
            usage = actual_usage or {
                "calls": 1,
                "rows": len(record_index),
                "bytes": int(object_metadata["size_bytes"]),
                "cost_units": 1,
            }
            cursor.execute(
                """
                UPDATE invst_query.query_attempt
                SET state = %s, call_finished_at = %s,
                    actual_calls = %s, actual_rows = %s,
                    actual_bytes = %s, actual_cost_units = %s,
                    receipt_id = %s
                WHERE attempt_id = %s
                """,
                (
                    "SUCCEEDED" if canonical_success else "DUPLICATE_SUCCESS",
                    now,
                    int(usage["calls"]),
                    int(usage["rows"]),
                    int(usage["bytes"]),
                    int(usage["cost_units"]),
                    receipt_id,
                    attempt_id,
                ),
            )
            if not canonical_success:
                cursor.execute(
                    """
                    SELECT * FROM invst_agent.wakeup_event
                    WHERE kind = 'ROUND_BARRIER' AND source_ref = %s
                    ORDER BY created_at LIMIT 1
                    """,
                    (str(action["round_id"]),),
                )
                return cursor.fetchone() or {
                    "kind": "DUPLICATE_SUCCESS",
                    "receipt_id": receipt_id,
                }
            cursor.execute(
                """
                SELECT count(*) AS pending FROM invst_query.query_action
                WHERE round_id = %s
                  AND state NOT IN ('SUCCEEDED', 'EMPTY', 'FAILED', 'BLOCKED', 'CANCELLED')
                """,
                (action["round_id"],),
            )
            if int(cursor.fetchone()["pending"]) != 0:
                return {"kind": "ACTION_TERMINAL", "receipt_id": receipt_id}
            cursor.execute(
                "UPDATE invst_core.round_record SET state = 'EVIDENCE_REVIEW' WHERE round_id = %s",
                (action["round_id"],),
            )
            next_state_version = int(action["state_version"]) + 1
            cursor.execute(
                """
                UPDATE invst_core.case_record
                SET lifecycle_status = 'RUNNING', sop_phase = 'REVIEWING',
                    state_version = %s, waiting_reason = NULL, waiting_ref = NULL
                WHERE case_id = %s AND state_version = %s
                RETURNING state_version
                """,
                (next_state_version, action["case_id"], action["state_version"]),
            )
            if cursor.fetchone() is None:
                raise DomainFailure(
                    ErrorScope.SYSTEM_CONSISTENCY,
                    "BARRIER_STATE_RACE",
                    "Barrier could not advance canonical case state",
                )
            dedupe_key = (
                f"{action['case_id']}:ROUND_BARRIER:{action['round_id']}:{next_state_version}"
            )
            event_id = new_uuid7()
            cursor.execute(
                """
                INSERT INTO invst_agent.wakeup_event
                    (event_id, case_id, dispatch_id, kind, source_ref,
                     source_state_version, dedupe_key, state, max_attempts)
                VALUES (%s, %s, %s, 'ROUND_BARRIER', %s, %s, %s, 'PENDING', 5)
                ON CONFLICT (dedupe_key) DO UPDATE SET dedupe_key = EXCLUDED.dedupe_key
                RETURNING *
                """,
                (
                    event_id,
                    action["case_id"],
                    action["dispatch_id"],
                    str(action["round_id"]),
                    next_state_version,
                    dedupe_key,
                ),
            )
            return cursor.fetchone()

    def fail_action(self, *, attempt_id: UUID, error_code: str) -> None:
        """Fail closed when the read-only Provider call cannot produce a Receipt."""

        with self._connect() as connection, connection.cursor() as cursor:
            cursor.execute(
                """
                SELECT qat.attempt_id, qat.action_id, qa.case_id, qa.round_id,
                       c.state_version, d.dispatch_id
                FROM invst_query.query_attempt qat
                JOIN invst_query.query_action qa USING (action_id)
                JOIN invst_core.case_record c USING (case_id)
                JOIN invst_agent.agent_dispatch d USING (case_id)
                WHERE qat.attempt_id = %s
                FOR UPDATE OF qat, qa, c
                """,
                (attempt_id,),
            )
            state = cursor.fetchone()
            if state is None:
                raise KeyError(attempt_id)
            digest = canonical_digest({"attempt_id": str(attempt_id), "error_code": error_code})
            cursor.execute(
                """
                UPDATE invst_query.query_attempt
                SET state = 'FAILED', call_finished_at = now(), error_scope = 'CASE_SCOPED',
                    error_code = %s, provider_error_digest = %s
                WHERE attempt_id = %s AND state = 'CALLING'
                """,
                (error_code, digest, attempt_id),
            )
            cursor.execute(
                """
                UPDATE invst_query.query_action
                SET state = 'BLOCKED', error_scope = 'CASE_SCOPED', error_code = %s,
                    lease_owner = NULL, lease_token = NULL, lease_expires_at = NULL
                WHERE action_id = %s AND state = 'LEASED'
                """,
                (error_code, state["action_id"]),
            )
            cursor.execute(
                """
                UPDATE invst_core.round_record
                SET state = 'BLOCKED', error_scope = 'CASE_SCOPED', error_code = %s,
                    ended_at = now()
                WHERE round_id = %s AND state <> 'COMMITTED'
                """,
                (error_code, state["round_id"]),
            )
            next_version = int(state["state_version"]) + 1
            cursor.execute(
                """
                UPDATE invst_core.case_record
                SET lifecycle_status = 'TERMINAL', sop_phase = 'TERMINAL',
                    investigation_result = 'BLOCKED', state_version = %s,
                    block_scope = 'CASE_SCOPED', terminal_reason_code = %s,
                    terminal_at = now(), waiting_reason = NULL, waiting_ref = NULL
                WHERE case_id = %s AND state_version = %s
                """,
                (next_version, error_code, state["case_id"], state["state_version"]),
            )
            cursor.execute(
                """
                UPDATE invst_agent.agent_dispatch
                SET runtime_status = 'FAILED', terminal_at = now()
                WHERE dispatch_id = %s
                """,
                (state["dispatch_id"],),
            )

    def record_activation_usage(
        self,
        activation_id: UUID,
        *,
        input_tokens: int,
        output_tokens: int,
        wall_time_ms: int = 0,
    ) -> None:
        with self._connect() as connection, connection.cursor() as cursor:
            cursor.execute(
                """
                SELECT activation_id, case_id, budget_json
                FROM invst_agent.agent_activation
                WHERE activation_id = %s FOR UPDATE
                """,
                (activation_id,),
            )
            activation = cursor.fetchone()
            if activation is None:
                raise KeyError(activation_id)
            total_tokens = input_tokens + output_tokens
            usage_by_resource = {"TOKENS": total_tokens, "WALL_TIME_MS": wall_time_ms}
            self._settle_activation_reservations_sql(
                cursor,
                activation=activation,
                actual_by_resource=usage_by_resource,
                outcome="completed",
            )
            cursor.execute(
                """
                UPDATE invst_agent.agent_activation
                SET usage_json = %s
                WHERE activation_id = %s
                """,
                (
                    Jsonb(
                        {
                            "input_tokens": input_tokens,
                            "output_tokens": output_tokens,
                            "total_tokens": input_tokens + output_tokens,
                            "wall_time_ms": wall_time_ms,
                        }
                    ),
                    activation_id,
                ),
            )
            if cursor.rowcount != 1:
                raise KeyError(activation_id)

    def record_model_invocation(self, invocation: Mapping[str, Any]) -> None:
        with self._connect() as connection, connection.cursor() as cursor:
            cursor.execute(
                """
                INSERT INTO invst_agent.model_invocation_audit
                    (invocation_id, case_id, activation_id, phase, state_version,
                     model_provider, model_id, prompt_bundle_version, prompt_digest,
                     input_digest, output_digest, input_tokens, output_tokens, latency_ms)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT (invocation_id) DO NOTHING
                """,
                (
                    invocation["invocation_id"],
                    invocation["case_id"],
                    invocation["activation_id"],
                    invocation["phase"],
                    invocation["state_version"],
                    invocation["model_provider"],
                    invocation["model_id"],
                    invocation["prompt_bundle_version"],
                    invocation["prompt_digest"],
                    invocation["input_digest"],
                    invocation["output_digest"],
                    invocation["input_tokens"],
                    invocation["output_tokens"],
                    invocation["latency_ms"],
                ),
            )

    def receipt_for_case(self, case_id: UUID) -> Row:
        with self._connect() as connection, connection.cursor() as cursor:
            cursor.execute(
                """
                SELECT r.*, ro.internal_object_locator, qa.action_id, qa.round_id, rr.round_no
                FROM invst_query.receipt r
                JOIN invst_query.raw_object_metadata ro USING (raw_object_id)
                JOIN invst_query.query_action qa
                  ON qa.canonical_receipt_id = r.receipt_id
                JOIN invst_core.round_record rr USING (round_id)
                WHERE r.case_id = %s AND r.validation_status = 'VALID'
                ORDER BY rr.round_no DESC LIMIT 1
                """,
                (case_id,),
            )
            row = cursor.fetchone()
            if row is None:
                raise DomainFailure(
                    ErrorScope.SYSTEM_CONSISTENCY,
                    "RECEIPT_MISSING",
                    "Canonical successful action has no Receipt",
                )
            row["record_index"] = row.pop("record_index_json")
            return row

    def receipts_for_case(self, case_id: UUID) -> list[Row]:
        with self._connect() as connection, connection.cursor() as cursor:
            cursor.execute(
                """
                SELECT r.*, ro.internal_object_locator, qa.action_id, qa.round_id, rr.round_no
                FROM invst_query.receipt r
                JOIN invst_query.raw_object_metadata ro USING (raw_object_id)
                JOIN invst_query.query_action qa
                  ON qa.canonical_receipt_id = r.receipt_id
                JOIN invst_core.round_record rr USING (round_id)
                WHERE r.case_id = %s AND r.validation_status = 'VALID'
                ORDER BY rr.round_no
                """,
                (case_id,),
            )
            rows = list(cursor.fetchall())
            for row in rows:
                row["record_index"] = row.pop("record_index_json")
            return rows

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
        with self._connect() as connection, connection.cursor() as cursor:
            cursor.execute(
                """
                INSERT INTO invst_audit.raw_evidence_access
                    (access_id, deployment_id, case_id, receipt_id, actor_id,
                     purpose, selector_digest, field_path_digest, result)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
                """,
                (
                    new_uuid7(),
                    deployment_id,
                    case_id,
                    receipt_id,
                    actor_id,
                    purpose,
                    canonical_digest(record_selectors),
                    canonical_digest(field_paths),
                    result,
                ),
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
        with self._connect() as connection, connection.cursor() as cursor:
            cursor.execute(
                """
                SELECT a.*, c.deployment_id, c.current_commit_id,
                       c.current_commit_seq, c.state_version, c.sop_phase,
                       r.round_id, r.round_no, r.input_commit_id, r.action_set_digest
                FROM invst_agent.agent_activation a
                JOIN invst_core.case_record c USING (case_id)
                JOIN invst_core.round_record r
                  ON r.case_id = c.case_id AND r.state = 'EVIDENCE_REVIEW'
                WHERE a.activation_id = %s
                ORDER BY r.round_no DESC
                LIMIT 1
                FOR UPDATE OF a, c, r
                """,
                (activation_id,),
            )
            state = cursor.fetchone()
            if state is None:
                raise DomainFailure(
                    ErrorScope.SYSTEM_CONSISTENCY,
                    "REVIEW_ROUND_MISSING",
                    "No evidence-review round is available for commit",
                )
            if (
                expected_state_version is not None
                and state["state_version"] != expected_state_version
            ):
                raise DomainFailure(
                    ErrorScope.ACTION_LOCAL,
                    "STALE_STATE",
                    "Canonical case version changed before round commit",
                )
            effect_key = f"round-commit:{state['round_id']}:{state['input_commit_id']}"
            cursor.execute(
                "SELECT commit_id FROM invst_core.case_commit WHERE effect_key = %s",
                (effect_key,),
            )
            existing = cursor.fetchone()
            if existing:
                return existing["commit_id"]
            if state["current_commit_id"] != state["input_commit_id"]:
                raise DomainFailure(
                    ErrorScope.SYSTEM_CONSISTENCY,
                    "ROUND_COMMIT_INPUT_MISMATCH",
                    "Round input commit is no longer canonical",
                )
            commit_id = new_uuid7()
            commit_seq = state["current_commit_seq"] + 1
            graph_digest = canonical_digest(graph)
            cursor.execute(
                """
                INSERT INTO invst_core.case_commit
                    (commit_id, case_id, commit_seq, parent_commit_id, round_id,
                     tree_version, graph_version, change_set_digest,
                     action_set_digest, effect_key)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                """,
                (
                    commit_id,
                    state["case_id"],
                    commit_seq,
                    state["current_commit_id"],
                    state["round_id"],
                    commit_seq,
                    commit_seq,
                    graph_digest,
                    state["action_set_digest"],
                    effect_key,
                ),
            )
            cursor.execute(
                """
                SELECT tree_document FROM invst_core.investigation_tree_version
                WHERE case_id = %s AND commit_id = %s
                """,
                (state["case_id"], state["current_commit_id"]),
            )
            previous_tree = cursor.fetchone()["tree_document"]
            cursor.execute(
                """
                SELECT r.receipt_id
                FROM invst_query.receipt r
                JOIN invst_query.query_attempt attempt USING (attempt_id)
                JOIN invst_query.query_action action USING (action_id)
                WHERE action.round_id = %s AND r.validation_status = 'VALID'
                ORDER BY r.created_at
                """,
                (state["round_id"],),
            )
            receipt_refs = [UUID(str(item["receipt_id"])) for item in cursor.fetchall()]
            tree_document = commit_investigation_tree(
                previous_tree,
                case_id=UUID(str(state["case_id"])),
                round_id=UUID(str(state["round_id"])),
                round_no=int(state["round_no"]),
                receipt_refs=receipt_refs,
                admitted_fact_refs=[UUID(str(item["fact_id"])) for item in graph["facts"]],
                planning_output=planning_output,
                evidence_review_output=evidence_review_output,
                continue_investigation=continue_investigation,
            ).model_dump(mode="json")
            cursor.execute(
                """
                INSERT INTO invst_core.investigation_tree_version
                    (case_id, tree_version, commit_id, commit_seq,
                     tree_document, document_digest)
                VALUES (%s, %s, %s, %s, %s, %s)
                """,
                (
                    state["case_id"],
                    commit_seq,
                    commit_id,
                    commit_seq,
                    Jsonb(tree_document),
                    canonical_digest(tree_document),
                ),
            )
            if evidence_review_output is not None:
                review_batch_id = new_uuid7()
                receipt_set_digest = canonical_digest(sorted(str(item) for item in receipt_refs))
                cursor.execute(
                    """
                    INSERT INTO invst_core.evidence_review_batch
                        (review_batch_id, case_id, round_id, receipt_set_json,
                         receipt_set_digest, input_commit_id, activation_id,
                         model_invocation_id, state, output_json, output_digest,
                         output_commit_id, committed_at)
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s,
                            'COMMITTED', %s, %s, %s, now())
                    """,
                    (
                        review_batch_id,
                        state["case_id"],
                        state["round_id"],
                        Jsonb([str(item) for item in receipt_refs]),
                        receipt_set_digest,
                        state["current_commit_id"],
                        activation_id,
                        model_invocation_id,
                        Jsonb(dict(evidence_review_output)),
                        canonical_digest(evidence_review_output),
                        commit_id,
                    ),
                )
                for index, inference in enumerate(
                    evidence_review_output.get("semantic_inferences", [])
                ):
                    cursor.execute(
                        """
                        INSERT INTO invst_core.hypothesis
                            (hypothesis_id, case_id, review_batch_id, first_commit_id,
                             inference_type, statement, suggested_gap, confidence,
                             supporting_bindings_json, hypothesis_digest)
                        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                        """,
                        (
                            new_uuid7(),
                            state["case_id"],
                            review_batch_id,
                            commit_id,
                            inference["inference_type"],
                            inference["statement"],
                            inference["suggested_gap"],
                            inference["confidence"],
                            Jsonb(inference.get("supporting_raw_bindings", [])),
                            canonical_digest([index, inference]),
                        ),
                    )
            cursor.execute(
                """
                INSERT INTO invst_core.evidence_graph_version
                    (case_id, graph_version, commit_id, commit_seq,
                     entity_count, relation_count, fact_count, digest)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
                """,
                (
                    state["case_id"],
                    commit_seq,
                    commit_id,
                    commit_seq,
                    len(graph["entities"]),
                    len(graph["relations"]),
                    len(graph["facts"]),
                    graph_digest,
                ),
            )
            for entity in graph["entities"]:
                cursor.execute(
                    """
                    INSERT INTO invst_core.evidence_entity
                        (entity_id, case_id, deployment_id, entity_type,
                         display_value, canonical_key_digest, first_commit_seq)
                    VALUES (%s, %s, %s, %s, %s, %s, %s)
                    ON CONFLICT DO NOTHING
                    """,
                    (
                        entity["entity_id"],
                        entity["case_id"],
                        entity["deployment_id"],
                        entity["entity_type"],
                        entity["display_value"],
                        entity["canonical_key_digest"],
                        commit_seq,
                    ),
                )
            for fact in graph["facts"]:
                cursor.execute(
                    """
                    INSERT INTO invst_core.observed_fact
                        (fact_id, case_id, fact_type, event_time,
                         normalized_payload, admitted_commit_id, receipt_id,
                         asset_source_mode, asset_source_ref)
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
                    ON CONFLICT (fact_id) DO NOTHING
                    """,
                    (
                        fact["fact_id"],
                        fact["case_id"],
                        fact["fact_type"],
                        fact["event_time"],
                        Jsonb(fact["normalized_payload"]),
                        commit_id,
                        fact["receipt_id"],
                        fact["asset_source_mode"],
                        fact["asset_source_ref"],
                    ),
                )
                binding = fact["binding"]
                cursor.execute(
                    """
                    INSERT INTO invst_core.observed_fact_binding
                        (fact_id, binding_index, field_name, receipt_id,
                         record_selector, field_path, raw_value_digest)
                    VALUES (%s, %s, %s, %s, %s, %s, %s)
                    ON CONFLICT (fact_id, binding_index) DO NOTHING
                    """,
                    (
                        fact["fact_id"],
                        binding["binding_index"],
                        binding["field_name"],
                        binding["receipt_id"],
                        binding["record_selector"],
                        binding["field_path"],
                        binding["raw_value_digest"],
                    ),
                )
            for relation in graph["relations"]:
                cursor.execute(
                    """
                    INSERT INTO invst_core.evidence_relation
                        (relation_id, case_id, from_entity_id, to_entity_id,
                         relation_type, first_commit_seq)
                    VALUES (%s, %s, %s, %s, %s, %s)
                    ON CONFLICT (case_id, from_entity_id, to_entity_id, relation_type)
                    DO UPDATE SET relation_type = EXCLUDED.relation_type
                    RETURNING relation_id
                    """,
                    (
                        relation["relation_id"],
                        relation["case_id"],
                        relation["from_entity_id"],
                        relation["to_entity_id"],
                        relation["relation_type"],
                        commit_seq,
                    ),
                )
                canonical_relation = cursor.fetchone()
                if canonical_relation is None:
                    raise RuntimeError("canonical relation upsert returned no identity")
                cursor.execute(
                    """
                    INSERT INTO invst_core.relation_fact_support
                        (relation_id, observed_fact_id) VALUES (%s, %s)
                    ON CONFLICT DO NOTHING
                    """,
                    (canonical_relation["relation_id"], relation["support_fact_id"]),
                )
            outbox_id = new_uuid7()
            cursor.execute(
                """
                INSERT INTO invst_projection.graph_projection_outbox
                    (outbox_id, case_id, commit_id, commit_seq,
                     payload_digest, state)
                VALUES (%s, %s, %s, %s, %s, 'PENDING')
                """,
                (outbox_id, state["case_id"], commit_id, commit_seq, graph_digest),
            )
            cursor.execute(
                """
                UPDATE invst_core.round_record
                SET state = 'COMMITTED', output_commit_id = %s, ended_at = now()
                WHERE round_id = %s
                """,
                (commit_id, state["round_id"]),
            )
            next_version = state["state_version"] + 1
            cursor.execute(
                """
                UPDATE invst_core.case_record
                SET current_commit_id = %s, current_commit_seq = %s,
                    lifecycle_status = 'RUNNING', sop_phase = %s,
                    state_version = %s, waiting_reason = NULL, waiting_ref = NULL
                WHERE case_id = %s AND state_version = %s
                """,
                (
                    commit_id,
                    commit_seq,
                    "PLANNING" if continue_investigation else "CONCLUDING",
                    next_version,
                    state["case_id"],
                    state["state_version"],
                ),
            )
            if cursor.rowcount != 1:
                raise DomainFailure(
                    ErrorScope.SYSTEM_CONSISTENCY,
                    "ROUND_COMMIT_STALE_STATE",
                    "Case changed during round commit",
                )
            self._insert_sop_decision_sql(
                cursor,
                activation=state,
                semantic_action="SUBMIT_EVIDENCE_REVIEW",
                output_state_version=next_version,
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
        with self._connect() as connection, connection.cursor() as cursor:
            cursor.execute(
                """
                SELECT a.*, c.state_version, c.sop_phase, c.current_commit_id,
                       c.deployment_id, c.alert_external_ref, c.asset_mode, d.task_id
                FROM invst_agent.agent_activation a
                JOIN invst_core.case_record c USING (case_id)
                JOIN invst_agent.agent_dispatch d USING (dispatch_id)
                WHERE a.activation_id = %s
                FOR UPDATE OF a, c, d
                """,
                (activation_id,),
            )
            state = cursor.fetchone()
            effect_key = f"terminal-success:{state['case_id']}:{state['current_commit_id']}"
            cursor.execute(
                "SELECT * FROM invst_core.case_outcome_effect WHERE effect_key = %s",
                (effect_key,),
            )
            existing = cursor.fetchone()
            if existing:
                return existing, False
            if not proof["valid"]:
                raise DomainFailure(
                    ErrorScope.CASE_SCOPED,
                    "CONCLUSION_NOT_QUALIFIED",
                    "Conclusion proof did not qualify",
                )
            if state["asset_mode"] == "CANDIDATE":
                cursor.execute(
                    """
                    SELECT 1 FROM invst_governance.case_escalation_decision
                    WHERE case_id = %s AND decision = 'APPROVE' LIMIT 1
                    """,
                    (state["case_id"],),
                )
                if cursor.fetchone() is None:
                    raise DomainFailure(
                        ErrorScope.CASE_SCOPED,
                        "CASE_ESCALATION_APPROVAL_REQUIRED",
                        "Candidate-mode success requires an approved case escalation decision",
                    )
            conclusion_candidate_id = None
            if conclusion_candidate is not None:
                conclusion_candidate_id = new_uuid7()
                cursor.execute(
                    """
                    INSERT INTO invst_core.conclusion_candidate
                        (conclusion_candidate_id, case_id, commit_id, activation_id,
                         model_invocation_id, strategy_version_ref, repair_index,
                         candidate_json, candidate_digest, state)
                    VALUES (%s, %s, %s, %s, %s, %s, 0, %s, %s, 'VERIFIED')
                    """,
                    (
                        conclusion_candidate_id,
                        state["case_id"],
                        state["current_commit_id"],
                        activation_id,
                        model_invocation_id,
                        report.strategy_version_ref,
                        Jsonb(dict(conclusion_candidate)),
                        canonical_digest(conclusion_candidate),
                    ),
                )
                cursor.execute(
                    """
                    INSERT INTO invst_core.conclusion_attempt
                        (conclusion_attempt_id, conclusion_candidate_id, attempt_index,
                         verifier_version, result, failure_codes, result_digest)
                    VALUES (%s, %s, 1, 'conclusion-verifier.v1', 'VALID', %s, %s)
                    """,
                    (
                        new_uuid7(),
                        conclusion_candidate_id,
                        Jsonb(list(proof.get("failure_codes", []))),
                        canonical_digest(proof),
                    ),
                )
            proof_id = new_uuid7()
            cursor.execute(
                """
                INSERT INTO invst_core.conclusion_proof
                    (proof_id, case_id, commit_id, strategy_version_ref, valid,
                     failure_codes, observed_fact_ids, receipt_ids,
                     proof_digest, verifier_version, conclusion_candidate_id)
                VALUES (%s, %s, %s, %s, true, %s, %s, %s, %s,
                        'conclusion-verifier.v1', %s)
                """,
                (
                    proof_id,
                    state["case_id"],
                    state["current_commit_id"],
                    report.strategy_version_ref,
                    Jsonb(proof["failure_codes"]),
                    Jsonb([str(value) for value in proof["observed_fact_ids"]]),
                    Jsonb([str(value) for value in proof["receipt_ids"]]),
                    proof["proof_digest"],
                    conclusion_candidate_id,
                ),
            )
            effect_id = new_uuid7()
            external_key = canonical_digest(
                [state["deployment_id"], state["alert_external_ref"], proof_id]
            )
            cursor.execute(
                """
                INSERT INTO invst_core.case_outcome_effect
                    (effect_id, case_id, proof_id, effect_type, effect_key,
                     external_idempotency_key, state)
                VALUES (%s, %s, %s, 'ESCALATE_ALERT', %s, %s, 'PENDING')
                RETURNING *
                """,
                (effect_id, state["case_id"], proof_id, effect_key, external_key),
            )
            effect = cursor.fetchone()
            report_row = report.model_copy(
                update={"external_action_status": ExternalActionStatus.PENDING}
            ).model_dump(mode="json")
            cursor.execute(
                """
                INSERT INTO invst_core.case_report
                    (case_id, task_id, proof_id, report_json,
                     report_digest, generated_at)
                VALUES (%s, %s, %s, %s, %s, %s)
                """,
                (
                    state["case_id"],
                    state["task_id"],
                    proof_id,
                    Jsonb(report_row),
                    canonical_digest(report_row),
                    report.generated_at,
                ),
            )
            next_version = state["state_version"] + 1
            cursor.execute(
                """
                UPDATE invst_core.case_record
                SET lifecycle_status = 'TERMINAL', sop_phase = 'TERMINAL',
                    investigation_result = 'SUCCEEDED',
                    external_action_status = 'PENDING', state_version = %s,
                    terminal_at = now()
                WHERE case_id = %s AND state_version = %s
                """,
                (next_version, state["case_id"], state["state_version"]),
            )
            if cursor.rowcount != 1:
                raise DomainFailure(
                    ErrorScope.ACTION_LOCAL,
                    "STALE_STATE",
                    "Case changed during terminal enactment",
                )
            cursor.execute(
                """
                UPDATE invst_agent.agent_dispatch
                SET runtime_status = 'TERMINAL', terminal_at = now()
                WHERE dispatch_id = %s
                """,
                (state["dispatch_id"],),
            )
            self._insert_sop_decision_sql(
                cursor,
                activation=state,
                semantic_action="SUBMIT_CONCLUSION_CANDIDATE",
                output_state_version=next_version,
                effect_key=effect_key,
                effect_refs=[str(proof_id), str(effect_id)],
            )
            completed = {**state, "state_version": next_version, "sop_phase": "TERMINAL"}
            self._finish_activation_sql(cursor, activation_id, completed, "COMPLETED", None)
            return effect, True

    def confirm_escalation(self, effect_id: UUID, provider_ref: str) -> None:
        with self._connect() as connection, connection.cursor() as cursor:
            cursor.execute(
                """
                UPDATE invst_core.case_outcome_effect
                SET state = 'CONFIRMED', provider_ref = %s, updated_at = now()
                WHERE effect_id = %s AND state <> 'CONFIRMED'
                RETURNING case_id
                """,
                (provider_ref, effect_id),
            )
            row = cursor.fetchone()
            if row is None:
                return
            cursor.execute(
                """
                UPDATE invst_core.case_record
                SET external_action_status = 'ESCALATED' WHERE case_id = %s
                """,
                (row["case_id"],),
            )
            cursor.execute(
                """
                UPDATE invst_core.case_report
                SET report_json = jsonb_set(report_json, '{external_action_status}', '"ESCALATED"')
                WHERE case_id = %s
                """,
                (row["case_id"],),
            )

    def finish_terminal_recovery(self, activation_id: UUID) -> None:
        with self._connect() as connection, connection.cursor() as cursor:
            cursor.execute(
                """
                SELECT a.*, c.state_version, c.sop_phase
                FROM invst_agent.agent_activation a
                JOIN invst_core.case_record c USING (case_id)
                WHERE activation_id = %s FOR UPDATE OF a, c
                """,
                (activation_id,),
            )
            state = cursor.fetchone()
            self._finish_activation_sql(cursor, activation_id, state, "SUPERSEDED", "STALE_STATE")

    def enqueue_recovery(self, case_id: UUID) -> Row:
        case = self.case_snapshot(case_id)
        with self._connect() as connection, connection.cursor() as cursor:
            cursor.execute(
                "SELECT dispatch_id FROM invst_agent.agent_dispatch WHERE case_id = %s",
                (case_id,),
            )
            dispatch = cursor.fetchone()
            return self._enqueue_wakeup_sql(
                cursor,
                event_id=new_uuid7(),
                case_id=case_id,
                dispatch_id=dispatch["dispatch_id"],
                kind="RECOVERY",
                source_ref=str(case["current_commit_id"]),
                source_state_version=case["state_version"],
                dedupe_key=f"{case_id}:RECOVERY:{case['state_version']}",
            )

    def enqueue_duplicate(self, event: Mapping[str, Any]) -> Row:
        with self._connect() as connection, connection.cursor() as cursor:
            return self._enqueue_wakeup_sql(
                cursor,
                event_id=new_uuid7(),
                case_id=event["case_id"],
                dispatch_id=event["dispatch_id"],
                kind=event["kind"],
                source_ref=event["source_ref"],
                source_state_version=event["source_state_version"],
                dedupe_key=event["dedupe_key"],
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
        with self._connect() as connection, connection.cursor() as cursor:
            cursor.execute(
                """
                SELECT * FROM invst_asset.candidate_working_copy
                WHERE deployment_id = %s AND data_source_instance_id = %s
                  AND status = 'ACTIVE'
                FOR UPDATE
                """,
                (deployment_id, data_source_instance_id),
            )
            existing = cursor.fetchone()
            if existing is not None and existing["content_digest"] == content_digest:
                return self._candidate_contract_sql(existing)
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
                cursor.execute(
                    """
                    INSERT INTO invst_asset.candidate_working_copy
                        (candidate_id, deployment_id, data_source_instance_id,
                         capability_snapshot_id, adapter_json, strategy_json,
                         combination_json, content_digest, updated_at,
                         updated_by_invocation_id, status)
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, 'ACTIVE')
                    RETURNING *
                    """,
                    (
                        candidate_id,
                        deployment_id,
                        data_source_instance_id,
                        capability_snapshot_id,
                        Jsonb(dict(adapter)),
                        Jsonb(dict(strategy)),
                        Jsonb(dict(combination)),
                        content_digest,
                        now,
                        invocation_id,
                    ),
                )
            else:
                cursor.execute(
                    """
                    UPDATE invst_asset.candidate_working_copy
                    SET capability_snapshot_id = %s, adapter_json = %s,
                        strategy_json = %s, combination_json = %s,
                        content_digest = %s, updated_at = %s,
                        updated_by_invocation_id = %s
                    WHERE candidate_id = %s AND content_digest = %s
                    RETURNING *
                    """,
                    (
                        capability_snapshot_id,
                        Jsonb(dict(adapter)),
                        Jsonb(dict(strategy)),
                        Jsonb(dict(combination)),
                        content_digest,
                        now,
                        invocation_id,
                        existing["candidate_id"],
                        expected_base_digest,
                    ),
                )
            candidate = cursor.fetchone()
            if candidate is None:
                raise DomainFailure(
                    ErrorScope.ACTION_LOCAL,
                    "CANDIDATE_CONFLICT",
                    "Candidate changed during compare-and-swap",
                )
            cursor.execute(
                """
                INSERT INTO invst_audit.candidate_digest_change
                    (change_id, candidate_id, old_digest, new_digest, invocation_id)
                VALUES (%s, %s, %s, %s, %s)
                """,
                (
                    new_uuid7(),
                    candidate["candidate_id"],
                    current_digest,
                    content_digest,
                    invocation_id,
                ),
            )
            return self._candidate_contract_sql(candidate)

    @staticmethod
    def _candidate_contract_sql(row: Mapping[str, Any]) -> Row:
        return {
            "candidate_id": row["candidate_id"],
            "deployment_id": row["deployment_id"],
            "data_source_instance_id": row["data_source_instance_id"],
            "capability_snapshot_id": row["capability_snapshot_id"],
            "content_digest": row["content_digest"],
            "status": row["status"],
            "adapter": row["adapter_json"],
            "strategy": row["strategy_json"],
            "combination": row["combination_json"],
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
        with self._connect() as connection, connection.cursor() as cursor:
            cursor.execute(
                "SELECT * FROM invst_governance.review_session WHERE effect_key = %s",
                (effect_key,),
            )
            existing = cursor.fetchone()
            if existing is not None:
                cursor.execute(
                    "SELECT state_version FROM invst_core.case_record WHERE case_id = %s",
                    (case_id,),
                )
                return self._review_contract_sql(existing, cursor.fetchone()["state_version"])
            cursor.execute(
                """
                SELECT c.*, p.valid, p.case_id AS proof_case_id,
                       cw.content_digest AS current_candidate_digest
                FROM invst_core.case_record c
                JOIN invst_core.conclusion_proof p ON p.proof_id = %s
                JOIN invst_asset.candidate_working_copy cw ON cw.candidate_id = %s
                WHERE c.case_id = %s
                FOR UPDATE OF c, cw
                """,
                (proof_id, candidate_id, case_id),
            )
            state = cursor.fetchone()
            if (
                state is None
                or state["asset_mode"] != "CANDIDATE"
                or state["candidate_id"] != candidate_id
            ):
                raise DomainFailure(
                    ErrorScope.CASE_SCOPED,
                    "CANDIDATE_CASE_MISMATCH",
                    "Review candidate is not pinned to the case",
                )
            if state["proof_case_id"] != case_id or not state["valid"]:
                raise DomainFailure(
                    ErrorScope.CASE_SCOPED,
                    "CONCLUSION_NOT_QUALIFIED",
                    "Candidate review requires a valid proof for this case",
                )
            if state["current_candidate_digest"] != candidate_digest:
                raise DomainFailure(
                    ErrorScope.ACTION_LOCAL,
                    "STALE_REVIEW",
                    "Candidate digest changed before review preparation",
                )
            review_id = new_uuid7()
            review_digest = canonical_digest(
                [case_id, proof_id, candidate_id, candidate_digest, display_refs]
            )
            cursor.execute(
                """
                INSERT INTO invst_governance.review_session
                    (review_session_id, case_id, proof_id, candidate_id,
                     candidate_digest, display_refs_json, review_digest,
                     effect_key, status)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, 'OPEN')
                RETURNING *
                """,
                (
                    review_id,
                    case_id,
                    proof_id,
                    candidate_id,
                    candidate_digest,
                    Jsonb(dict(display_refs)),
                    review_digest,
                    effect_key,
                ),
            )
            review = cursor.fetchone()
            next_version = int(state["state_version"]) + 1
            cursor.execute(
                """
                UPDATE invst_core.case_record
                SET lifecycle_status = 'WAITING_HUMAN', sop_phase = 'CONCLUDING',
                    state_version = %s, waiting_reason = 'WAITING_HUMAN', waiting_ref = %s
                WHERE case_id = %s AND state_version = %s
                """,
                (next_version, str(review_id), case_id, state["state_version"]),
            )
            if cursor.rowcount != 1:
                raise DomainFailure(
                    ErrorScope.ACTION_LOCAL,
                    "STALE_STATE",
                    "Case changed during review preparation",
                )
            return self._review_contract_sql(review, next_version)

    @staticmethod
    def _review_contract_sql(row: Mapping[str, Any], state_version: int) -> Row:
        return {
            "review_session_id": row["review_session_id"],
            "case_id": row["case_id"],
            "proof_id": row["proof_id"],
            "candidate_id": row["candidate_id"],
            "candidate_digest": row["candidate_digest"],
            "review_digest": row["review_digest"],
            "state_version": state_version,
        }

    def submit_review_decisions(self, request: Mapping[str, Any]) -> Row:
        with self._connect() as connection, connection.cursor() as cursor:
            cursor.execute(
                """
                SELECT rs.*, c.deployment_id, c.state_version, c.lifecycle_status,
                       cw.content_digest AS current_candidate_digest,
                       cw.capability_snapshot_id, cw.adapter_json, cw.strategy_json,
                       cw.combination_json, cw.data_source_instance_id,
                       d.dispatch_id, d.subagent_thread_id
                FROM invst_governance.review_session rs
                JOIN invst_core.case_record c ON c.case_id = rs.case_id
                JOIN invst_asset.candidate_working_copy cw
                  ON cw.candidate_id = rs.candidate_id
                JOIN invst_agent.agent_dispatch d ON d.case_id = rs.case_id
                WHERE rs.review_session_id = %s
                FOR UPDATE OF rs, c, cw
                """,
                (request["review_session_id"],),
            )
            review = cursor.fetchone()
            if review is None:
                raise DomainFailure(
                    ErrorScope.ACTION_LOCAL, "REVIEW_NOT_FOUND", "Review session does not exist"
                )
            actor = request["actor"]
            if actor["deployment_id"] != review["deployment_id"]:
                raise DomainFailure(
                    ErrorScope.CASE_SCOPED,
                    "APPROVAL_DENIED",
                    "Reviewer is outside the deployment scope",
                )
            if (
                request["review_digest"] != review["review_digest"]
                or request["current_candidate_digest"] != review["current_candidate_digest"]
                or review["candidate_digest"] != review["current_candidate_digest"]
            ):
                cursor.execute(
                    """
                    UPDATE invst_governance.review_session SET status = 'STALE'
                    WHERE review_session_id = %s
                    """,
                    (review["review_session_id"],),
                )
                connection.commit()
                raise DomainFailure(
                    ErrorScope.ACTION_LOCAL,
                    "STALE_REVIEW",
                    "Review or candidate digest changed after the page was loaded",
                )
            roles = set(actor["roles"])
            case_decision_id = self._put_decision_sql(
                cursor,
                table="case_escalation_decision",
                decision=request.get("case_escalation"),
                required_role="CASE_REVIEWER",
                roles=roles,
                columns={
                    "review_session_id": review["review_session_id"],
                    "case_id": review["case_id"],
                    "proof_id": review["proof_id"],
                    "review_digest": review["review_digest"],
                    "actor_id": actor["actor_id"],
                },
            )
            asset_decision_id = self._put_decision_sql(
                cursor,
                table="asset_promotion_decision",
                decision=request.get("asset_promotion"),
                required_role="ASSET_APPROVER",
                roles=roles,
                columns={
                    "review_session_id": review["review_session_id"],
                    "candidate_id": review["candidate_id"],
                    "candidate_digest": review["candidate_digest"],
                    "capability_snapshot_id": review["capability_snapshot_id"],
                    "actor_id": actor["actor_id"],
                },
            )
            approved_id = self._promote_candidate_sql(
                cursor, review, asset_decision_id, request.get("asset_promotion")
            )
            cursor.execute(
                """
                UPDATE invst_governance.review_session
                SET status = 'SUBMITTED', submitted_at = COALESCE(submitted_at, now())
                WHERE review_session_id = %s
                """,
                (review["review_session_id"],),
            )
            next_version = int(review["state_version"])
            if review["lifecycle_status"] == "WAITING_HUMAN":
                next_version += 1
                cursor.execute(
                    """
                    UPDATE invst_core.case_record
                    SET lifecycle_status = 'RUNNING', state_version = %s,
                        waiting_reason = NULL, waiting_ref = NULL
                    WHERE case_id = %s AND state_version = %s
                    """,
                    (next_version, review["case_id"], review["state_version"]),
                )
            dedupe_key = (
                f"{review['case_id']}:APPROVAL:{review['review_session_id']}:"
                f"{review['review_digest']}"
            )
            event = self._enqueue_wakeup_sql(
                cursor,
                event_id=new_uuid7(),
                case_id=review["case_id"],
                dispatch_id=review["dispatch_id"],
                kind="APPROVAL",
                source_ref=str(review["review_session_id"]),
                source_state_version=next_version,
                dedupe_key=dedupe_key,
            )
            return {
                "review_session_id": review["review_session_id"],
                "case_decision_id": case_decision_id,
                "asset_decision_id": asset_decision_id,
                "approved_asset_version_id": approved_id,
                "wakeup_event_id": event["event_id"],
                "subagent_thread_id": review["subagent_thread_id"],
            }

    def _put_decision_sql(
        self,
        cursor: psycopg.Cursor[Row],
        *,
        table: str,
        decision: Mapping[str, Any] | None,
        required_role: str,
        roles: set[str],
        columns: Mapping[str, Any],
    ) -> UUID | None:
        if decision is None:
            return None
        if required_role not in roles:
            raise DomainFailure(
                ErrorScope.CASE_SCOPED,
                "APPROVAL_DENIED",
                f"Decision requires {required_role}",
            )
        cursor.execute(
            f"SELECT decision_id, decision FROM invst_governance.{table} WHERE effect_key = %s",
            (decision["effect_key"],),
        )
        existing = cursor.fetchone()
        if existing is not None:
            if existing["decision"] != decision["decision"]:
                raise DomainFailure(
                    ErrorScope.ACTION_LOCAL,
                    "IDEMPOTENCY_MISMATCH",
                    "Decision effect key was reused with different content",
                )
            return existing["decision_id"]
        decision_id = new_uuid7()
        payload = dict(columns)
        payload.update(
            {
                "decision": decision["decision"],
                "reason": decision["reason"],
                "effect_key": decision["effect_key"],
            }
        )
        names = list(payload)
        values = [payload[name] for name in names]
        placeholders = ", ".join(["%s"] * (len(names) + 1))
        cursor.execute(
            f"INSERT INTO invst_governance.{table} (decision_id, {', '.join(names)}) "
            f"VALUES ({placeholders})",
            (decision_id, *values),
        )
        return decision_id

    def _promote_candidate_sql(
        self,
        cursor: psycopg.Cursor[Row],
        review: Mapping[str, Any],
        decision_id: UUID | None,
        decision: Mapping[str, Any] | None,
    ) -> UUID | None:
        if decision_id is None or decision is None or decision["decision"] != "APPROVE":
            return None
        cursor.execute(
            """
            SELECT asset_bundle_version_id
            FROM invst_asset.approved_asset_bundle_version
            WHERE source_candidate_id = %s AND approved_candidate_digest = %s
            """,
            (review["candidate_id"], review["candidate_digest"]),
        )
        existing = cursor.fetchone()
        if existing is not None:
            return existing["asset_bundle_version_id"]
        asset_id = new_uuid7()
        cursor.execute(
            """
            INSERT INTO invst_asset.approved_asset_bundle_version
                (asset_bundle_version_id, deployment_id, source_candidate_id,
                 approved_candidate_digest, adapter_json, strategy_json,
                 combination_json, capability_compatibility_json, version,
                 strategy_version_ref, approved_by_decision_id, approved_at, status)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, now(), 'APPROVED')
            """,
            (
                asset_id,
                review["deployment_id"],
                review["candidate_id"],
                review["candidate_digest"],
                Jsonb(review["adapter_json"]),
                Jsonb(review["strategy_json"]),
                Jsonb(review["combination_json"]),
                Jsonb({"capability_snapshot_id": str(review["capability_snapshot_id"])}),
                f"candidate-{str(review['candidate_digest'])[:12]}",
                f"candidate:{review['candidate_digest']}",
                decision_id,
            ),
        )
        cursor.execute(
            """
            UPDATE invst_asset.candidate_working_copy SET status = 'PROMOTED'
            WHERE candidate_id = %s AND content_digest = %s
            """,
            (review["candidate_id"], review["candidate_digest"]),
        )
        return asset_id

    def revoke_asset_version(
        self, asset_bundle_version_id: UUID, *, actor_id: str, reason: str, effect_key: str
    ) -> None:
        with self._connect() as connection, connection.cursor() as cursor:
            revocation_id = new_uuid7()
            cursor.execute(
                """
                INSERT INTO invst_governance.asset_revocation
                    (revocation_id, asset_bundle_version_id, actor_id, reason,
                     effective_at, effect_key)
                VALUES (%s, %s, %s, %s, now(), %s)
                ON CONFLICT (effect_key) DO NOTHING
                RETURNING revocation_id
                """,
                (revocation_id, asset_bundle_version_id, actor_id, reason, effect_key),
            )
            if cursor.fetchone() is not None:
                cursor.execute(
                    """
                    UPDATE invst_asset.approved_asset_bundle_version
                    SET status = 'REVOKED'
                    WHERE asset_bundle_version_id = %s
                    """,
                    (asset_bundle_version_id,),
                )

    def load_approved_asset(self, deployment_id: UUID) -> Row | None:
        with self._connect() as connection, connection.cursor() as cursor:
            cursor.execute(
                """
                SELECT * FROM invst_asset.approved_asset_bundle_version
                WHERE deployment_id = %s AND status = 'APPROVED'
                ORDER BY approved_at DESC LIMIT 1
                """,
                (deployment_id,),
            )
            return cursor.fetchone()

    def claim_projection(self, owner: str) -> Row | None:
        now = datetime.now(UTC)
        with self._connect() as connection, connection.cursor() as cursor:
            cursor.execute(
                """
                SELECT * FROM invst_projection.graph_projection_outbox
                WHERE state = 'PENDING'
                   OR (state = 'LEASED' AND lease_expires_at <= %s)
                ORDER BY case_id, commit_seq
                FOR UPDATE SKIP LOCKED LIMIT 1
                """,
                (now,),
            )
            row = cursor.fetchone()
            if row is None:
                return None
            cursor.execute(
                """
                UPDATE invst_projection.graph_projection_outbox
                SET state = 'LEASED', attempts = attempts + 1,
                    lease_token = %s, lease_expires_at = %s
                WHERE outbox_id = %s
                """,
                (str(new_uuid7()), now + timedelta(seconds=60), row["outbox_id"]),
            )
            return {**row, "state": "LEASED", "lease_owner": owner}

    def canonical_graph_at_commit(self, case_id: UUID, commit_id: UUID) -> Row:
        with self._connect() as connection, connection.cursor() as cursor:
            cursor.execute(
                """
                SELECT commit_seq FROM invst_core.case_commit
                WHERE case_id = %s AND commit_id = %s
                """,
                (case_id, commit_id),
            )
            commit = cursor.fetchone()
            if commit is None:
                raise KeyError(commit_id)
            commit_seq = int(commit["commit_seq"])
            cursor.execute(
                """
                SELECT * FROM invst_core.evidence_entity
                WHERE case_id = %s AND first_commit_seq <= %s
                """,
                (case_id, commit_seq),
            )
            entities = cursor.fetchall()
            cursor.execute(
                """
                SELECT f.* FROM invst_core.observed_fact f
                JOIN invst_core.case_commit cc ON cc.commit_id = f.admitted_commit_id
                WHERE f.case_id = %s AND cc.commit_seq <= %s
                """,
                (case_id, commit_seq),
            )
            facts = cursor.fetchall()
            cursor.execute(
                """
                SELECT r.*,
                       COALESCE(jsonb_agg(s.observed_fact_id::text)
                           FILTER (WHERE s.observed_fact_id IS NOT NULL), '[]')
                           AS support_fact_ids
                FROM invst_core.evidence_relation r
                LEFT JOIN invst_core.relation_fact_support s USING (relation_id)
                WHERE r.case_id = %s AND r.first_commit_seq <= %s
                GROUP BY r.relation_id
                """,
                (case_id, commit_seq),
            )
            relations = cursor.fetchall()
            normalized = self._normalize_graph_sql(entities, facts, relations)
            return {
                "case_id": case_id,
                "commit_id": commit_id,
                "commit_seq": commit_seq,
                **normalized,
                "graph_digest": canonical_digest(normalized),
            }

    def investigation_tree_at_commit(self, case_id: UUID, commit_id: UUID) -> Row:
        with self._connect() as connection, connection.cursor() as cursor:
            cursor.execute(
                """
                SELECT tree_document FROM invst_core.investigation_tree_version
                WHERE case_id = %s AND commit_id = %s
                """,
                (case_id, commit_id),
            )
            row = cursor.fetchone()
            if row is None:
                raise KeyError(commit_id)
            return dict(row["tree_document"])

    @staticmethod
    def _normalize_graph_sql(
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
        with self._connect() as connection, connection.cursor() as cursor:
            cursor.execute(
                """
                UPDATE invst_projection.graph_projection_outbox
                SET state = 'PROJECTED', lease_token = NULL, lease_expires_at = NULL
                WHERE outbox_id = %s
                RETURNING case_id
                """,
                (outbox_id,),
            )
            row = cursor.fetchone()
            if row is None:
                raise KeyError(outbox_id)
            cursor.execute(
                """
                SELECT commit_seq FROM invst_projection.graph_projection_outbox
                WHERE case_id = %s AND state = 'PROJECTED' ORDER BY commit_seq
                """,
                (row["case_id"],),
            )
            projected = {int(item["commit_seq"]) for item in cursor.fetchall()}
            watermark = 0
            while watermark + 1 in projected:
                watermark += 1
            cursor.execute(
                """
                INSERT INTO invst_projection.projection_watermark
                    (case_id, highest_contiguous_commit_seq)
                VALUES (%s, %s)
                ON CONFLICT (case_id) DO UPDATE
                SET highest_contiguous_commit_seq = EXCLUDED.highest_contiguous_commit_seq,
                    updated_at = now()
                """,
                (row["case_id"], watermark),
            )

    def projection_watermark(self, case_id: UUID) -> int:
        with self._connect() as connection, connection.cursor() as cursor:
            cursor.execute(
                """
                SELECT highest_contiguous_commit_seq
                FROM invst_projection.projection_watermark WHERE case_id = %s
                """,
                (case_id,),
            )
            row = cursor.fetchone()
            return int(row["highest_contiguous_commit_seq"]) if row is not None else 0

    def list_case_commits(self, case_id: UUID) -> list[UUID]:
        with self._connect() as connection, connection.cursor() as cursor:
            cursor.execute(
                """
                SELECT commit_id FROM invst_core.case_commit
                WHERE case_id = %s ORDER BY commit_seq
                """,
                (case_id,),
            )
            return [row["commit_id"] for row in cursor.fetchall()]

    def _enqueue_wakeup_sql(
        self,
        cursor: psycopg.Cursor[Row],
        *,
        event_id: UUID,
        case_id: UUID,
        dispatch_id: UUID,
        kind: str,
        source_ref: str,
        source_state_version: int,
        dedupe_key: str,
    ) -> Row:
        cursor.execute(
            """
            INSERT INTO invst_agent.wakeup_event
                (event_id, case_id, dispatch_id, kind, source_ref,
                 source_state_version, dedupe_key, state, max_attempts)
            VALUES (%s, %s, %s, %s, %s, %s, %s, 'PENDING', 5)
            ON CONFLICT (dedupe_key) DO UPDATE SET dedupe_key = EXCLUDED.dedupe_key
            RETURNING *
            """,
            (
                event_id,
                case_id,
                dispatch_id,
                kind,
                source_ref,
                source_state_version,
                dedupe_key,
            ),
        )
        return cursor.fetchone()

    @classmethod
    def _reserve_action_budgets_sql(
        cls,
        cursor: psycopg.Cursor[Row],
        *,
        state: Mapping[str, Any],
        round_id: UUID,
        action_id: UUID,
        query_plan: Mapping[str, Any],
        limits: Mapping[str, int] | None,
    ) -> list[dict[str, Any]]:
        if limits is None:
            return []
        normalized_limits = {str(key).lower(): int(value) for key, value in limits.items()}
        estimated = query_plan["estimated_usage"]
        resource_amounts = {
            "CALLS": int(estimated["calls"]),
            "ROWS": int(estimated["rows"]),
            "BYTES": int(estimated["bytes"]),
            "COST_UNITS": int(estimated["cost_units"]),
        }
        scopes = (
            ("DEPLOYMENT", UUID(str(state["deployment_id"]))),
            ("CASE", UUID(str(state["case_id"]))),
            ("ROUND", round_id),
            ("ACTION", action_id),
        )
        refs: list[dict[str, Any]] = []
        for scope_type, scope_ref in scopes:
            for resource, amount in resource_amounts.items():
                if amount <= 0:
                    continue
                base_limit = normalized_limits.get(resource.lower())
                limit = normalized_limits.get(
                    f"{scope_type.lower()}_{resource.lower()}",
                    base_limit * 1024
                    if base_limit is not None and scope_type == "DEPLOYMENT"
                    else base_limit,
                )
                if limit is None or limit <= 0:
                    raise ValueError(f"missing finite {resource} budget for {scope_type}")
                reservation_id = cls._reserve_budget_sql(
                    cursor,
                    scope_type=scope_type,
                    scope_ref=scope_ref,
                    resource=resource,
                    limit=limit,
                    amount=amount,
                    effect_key=(
                        f"query-action:{action_id}:{scope_type}:{scope_ref}:{resource}:reserve"
                    ),
                )
                refs.append(
                    {
                        "scope_type": scope_type,
                        "scope_ref": str(scope_ref),
                        "resource": resource,
                        "reservation_id": str(reservation_id),
                        "amount": amount,
                    }
                )
        base_action_limit = normalized_limits.get("actions")
        if base_action_limit is None or base_action_limit <= 0:
            raise ValueError("missing finite ACTIONS budget")
        for scope_type, scope_ref in scopes[:3]:
            action_limit = normalized_limits.get(
                f"{scope_type.lower()}_actions",
                base_action_limit * 1024 if scope_type == "DEPLOYMENT" else base_action_limit,
            )
            reservation_id = cls._reserve_budget_sql(
                cursor,
                scope_type=scope_type,
                scope_ref=scope_ref,
                resource="ACTIONS",
                limit=action_limit,
                amount=1,
                effect_key=f"query-action:{action_id}:{scope_type}:{scope_ref}:ACTIONS:reserve",
            )
            cls._settle_budget_sql(
                cursor,
                reservation_id=reservation_id,
                actual=1,
                effect_key=f"query-action:{action_id}:{scope_type}:{scope_ref}:ACTIONS:settle",
            )
        return refs

    @classmethod
    def _settle_activation_reservations_sql(
        cls,
        cursor: psycopg.Cursor[Row],
        *,
        activation: Mapping[str, Any],
        actual_by_resource: Mapping[str, int],
        outcome: str,
    ) -> None:
        reservations = activation["budget_json"].get("reservation_refs", [])
        if not reservations:
            raise RuntimeError("activation has no pre-execution token/wall-time reservations")
        activation_id = UUID(str(activation["activation_id"]))
        for reservation in reservations:
            resource = str(reservation["resource"])
            cls._settle_budget_sql(
                cursor,
                reservation_id=UUID(str(reservation["reservation_id"])),
                actual=int(actual_by_resource[resource]),
                effect_key=(
                    f"activation:{activation_id}:{reservation['scope_type']}:{resource}:{outcome}"
                ),
            )

    @staticmethod
    def _reserve_budget_sql(
        cursor: psycopg.Cursor[Row],
        *,
        scope_type: str,
        scope_ref: UUID,
        resource: str,
        limit: int,
        amount: int,
        effect_key: str,
    ) -> UUID:
        account_id = new_uuid7()
        cursor.execute(
            """
            INSERT INTO invst_query.budget_account
                (account_id, scope_type, scope_ref, resource, limit_amount)
            VALUES (%s, %s, %s, %s, %s)
            ON CONFLICT (scope_type, scope_ref, resource) DO NOTHING
            """,
            (account_id, scope_type, scope_ref, resource, limit),
        )
        cursor.execute(
            """
            SELECT * FROM invst_query.budget_account
            WHERE scope_type = %s AND scope_ref = %s AND resource = %s
            FOR UPDATE
            """,
            (scope_type, scope_ref, resource),
        )
        account = cursor.fetchone()
        if int(account["limit_amount"]) != limit:
            raise ValueError("existing budget account has a different finite limit")
        cursor.execute(
            """
            SELECT reservation_id, amount
            FROM invst_query.budget_reservation
            WHERE effect_key = %s
            """,
            (effect_key,),
        )
        existing = cursor.fetchone()
        if existing is not None:
            if int(existing["amount"]) != amount:
                raise ValueError("budget effect key reused with a different amount")
            return UUID(str(existing["reservation_id"]))
        reserved_after = int(account["reserved_amount"]) + amount
        consumed_after = int(account["consumed_amount"])
        if reserved_after + consumed_after > int(account["limit_amount"]):
            raise DomainFailure(
                ErrorScope.ACTION_LOCAL,
                "BUDGET_EXCEEDED",
                f"{scope_type} {resource} budget is exhausted",
            )
        reservation_id = new_uuid7()
        cursor.execute(
            """
            INSERT INTO invst_query.budget_reservation
                (reservation_id, account_id, effect_key, amount, state)
            VALUES (%s, %s, %s, %s, 'ACTIVE')
            """,
            (reservation_id, account["account_id"], effect_key, amount),
        )
        cursor.execute(
            "UPDATE invst_query.budget_account SET reserved_amount = %s WHERE account_id = %s",
            (reserved_after, account["account_id"]),
        )
        cursor.execute(
            """
            INSERT INTO invst_query.budget_ledger_entry
                (ledger_entry_id, account_id, reservation_id, effect_key, kind,
                 amount, reserved_after, consumed_after)
            VALUES (%s, %s, %s, %s, 'RESERVE', %s, %s, %s)
            """,
            (
                new_uuid7(),
                account["account_id"],
                reservation_id,
                effect_key,
                amount,
                reserved_after,
                consumed_after,
            ),
        )
        return reservation_id

    @staticmethod
    def _settle_budget_sql(
        cursor: psycopg.Cursor[Row],
        *,
        reservation_id: UUID,
        actual: int,
        effect_key: str,
    ) -> None:
        cursor.execute(
            "SELECT * FROM invst_query.budget_reservation WHERE reservation_id = %s FOR UPDATE",
            (reservation_id,),
        )
        reservation = cursor.fetchone()
        if reservation["state"] == "SETTLED":
            return
        cursor.execute(
            "SELECT * FROM invst_query.budget_account WHERE account_id = %s FOR UPDATE",
            (reservation["account_id"],),
        )
        account = cursor.fetchone()
        reserved_after = int(account["reserved_amount"]) - int(reservation["amount"])
        consumed_after = int(account["consumed_amount"]) + actual
        if reserved_after + consumed_after > int(account["limit_amount"]):
            raise DomainFailure(
                ErrorScope.ACTION_LOCAL,
                "BUDGET_EXCEEDED",
                f"{account['scope_type']} {account['resource']} budget is exhausted",
            )
        cursor.execute(
            """
            UPDATE invst_query.budget_account
            SET reserved_amount = %s, consumed_amount = %s WHERE account_id = %s
            """,
            (reserved_after, consumed_after, account["account_id"]),
        )
        cursor.execute(
            """
            UPDATE invst_query.budget_reservation
            SET state = 'SETTLED', settlement_effect_key = %s,
                actual_amount = %s, settled_at = now()
            WHERE reservation_id = %s
            """,
            (effect_key, actual, reservation_id),
        )
        cursor.execute(
            """
            INSERT INTO invst_query.budget_ledger_entry
                (ledger_entry_id, account_id, reservation_id, effect_key, kind,
                 amount, reserved_after, consumed_after)
            VALUES (%s, %s, %s, %s, 'CONSUME', %s, %s, %s)
            """,
            (
                new_uuid7(),
                account["account_id"],
                reservation_id,
                effect_key,
                actual,
                reserved_after,
                consumed_after,
            ),
        )
        released = int(reservation["amount"]) - actual
        if released > 0:
            cursor.execute(
                """
                INSERT INTO invst_query.budget_ledger_entry
                    (ledger_entry_id, account_id, reservation_id, effect_key, kind,
                     amount, reserved_after, consumed_after)
                VALUES (%s, %s, %s, %s, 'RELEASE', %s, %s, %s)
                """,
                (
                    new_uuid7(),
                    account["account_id"],
                    reservation_id,
                    f"{effect_key}:release",
                    released,
                    reserved_after,
                    consumed_after,
                ),
            )

    def _insert_sop_decision_sql(
        self,
        cursor: psycopg.Cursor[Row],
        *,
        activation: Mapping[str, Any],
        semantic_action: str,
        output_state_version: int,
        effect_key: str,
        effect_refs: list[str],
    ) -> None:
        cursor.execute(
            """
            INSERT INTO invst_agent.sop_decision
                (sop_decision_id, case_id, activation_id, tool_call_id,
                 input_state_version, input_phase, semantic_action,
                 payload_ref, payload_digest, rationale, result,
                 output_state_version, effect_key, effect_refs)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s,
                    'deterministic T-002 semantic driver', 'ACCEPTED',
                    %s, %s, %s)
            ON CONFLICT (effect_key) DO NOTHING
            """,
            (
                new_uuid7(),
                activation["case_id"],
                activation["activation_id"],
                f"fake:{semantic_action.lower()}",
                activation["input_state_version"],
                activation["input_phase"],
                semantic_action,
                f"payload:{effect_key}",
                canonical_digest(effect_refs),
                output_state_version,
                effect_key,
                Jsonb(effect_refs),
            ),
        )

    def _finish_activation_sql(
        self,
        cursor: psycopg.Cursor[Row],
        activation_id: UUID,
        state: Mapping[str, Any],
        activation_state: str,
        yield_reason: str | None,
    ) -> None:
        cursor.execute(
            """
            UPDATE invst_agent.agent_activation
            SET state = %s, output_state_version = %s, output_phase = %s,
                yield_reason = %s, ended_at = now(), lease_owner = NULL,
                lease_token = NULL, lease_expires_at = NULL
            WHERE activation_id = %s
            """,
            (
                activation_state,
                state["state_version"],
                state["sop_phase"],
                yield_reason,
                activation_id,
            ),
        )
