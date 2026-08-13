# pyright: reportArgumentType=false
# pyright: reportCallIssue=false
# pyright: reportOptionalSubscript=false
# pyright: reportReturnType=false
"""PostgreSQL persistence for provider-backed evaluations and CaseEvents."""

import json
from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from invst.application.evaluation.models import (
    CatalogIdentity,
    EvaluationStartResult,
    ModelRuntimeConfiguration,
    ProviderCatalogSnapshot,
    StartEvaluationCommand,
)
from invst.application.evaluation.service import (
    CatalogStale,
    EvaluationNotFound,
    EventCursorError,
)
from invst.application.ids import canonical_digest, new_uuid7
from invst.application.investigation_tree import initial_investigation_tree
from invst.contracts.autonomy import (
    CaseEvent,
    CaseEventKind,
    EvaluationInvalidReason,
    EvaluationMode,
    EvaluationRun,
    EvaluationRunState,
    EvaluationValidity,
    EvaluationValidityStatus,
    ProviderAlertDescriptor,
    ProviderBaselineVersion,
)
from invst.contracts.compiler import CompilerAssetRef
from invst.contracts.enums import AssetMode
from invst.contracts.tools.supervisor import InitialEntityRef, StartAlertTracingRequest

Row = dict[str, Any]
_ZERO_UUID = UUID(int=0)


class PostgresEvaluationRepository:
    def __init__(self, dsn: str) -> None:
        self._dsn = dsn

    def _connect(self) -> psycopg.Connection[Row]:
        return psycopg.connect(self._dsn, row_factory=dict_row)

    def catalog_identity(self) -> CatalogIdentity:
        """Resolve catalog scope from the active deployment without inventing authority."""

        with self._connect() as connection, connection.cursor() as cursor:
            cursor.execute(
                """
                SELECT ds.data_source_instance_id, ds.capability_snapshot_id
                FROM invst_core.deployment d
                JOIN invst_asset.data_source_instance ds USING (deployment_id)
                JOIN invst_asset.capability_snapshot cs
                  ON cs.capability_snapshot_id = ds.capability_snapshot_id
                WHERE d.status = 'ACTIVE' AND ds.status = 'ACTIVE' AND cs.status = 'CURRENT'
                ORDER BY ds.data_source_instance_id
                LIMIT 1
                """
            )
            row = cursor.fetchone()
        if row is None:
            return CatalogIdentity(_ZERO_UUID, _ZERO_UUID)
        return CatalogIdentity(
            source_instance_ref=UUID(str(row["data_source_instance_id"])),
            capability_snapshot_ref=UUID(str(row["capability_snapshot_id"])),
        )

    def save_catalog(self, catalog: ProviderCatalogSnapshot) -> None:
        baseline = catalog.baseline
        with self._connect() as connection, connection.cursor() as cursor:
            cursor.execute(
                """
                INSERT INTO invst_evaluation.provider_baseline_version
                    (provider_baseline_ref, provider_id, dataset_id, dataset_version,
                     catalog_version, query_contract_version, catalog_digest,
                     capability_snapshot_ref, query_capability_refs,
                     scope_semantics_version, provenance_refs, read_only, status,
                     content_digest)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, true, %s, %s)
                ON CONFLICT (provider_baseline_ref) DO NOTHING
                """,
                (
                    baseline.provider_baseline_ref,
                    baseline.provider_id,
                    baseline.dataset_id,
                    baseline.dataset_version,
                    baseline.catalog_version,
                    baseline.query_contract_version,
                    baseline.catalog_digest,
                    baseline.capability_snapshot_ref,
                    Jsonb(baseline.query_capability_refs),
                    baseline.scope_semantics_version,
                    Jsonb(baseline.provenance_refs),
                    baseline.status.value,
                    baseline.content_digest,
                ),
            )
            cursor.execute(
                """
                SELECT content_digest
                FROM invst_evaluation.provider_baseline_version
                WHERE provider_baseline_ref = %s
                """,
                (baseline.provider_baseline_ref,),
            )
            stored = cursor.fetchone()
            if stored is None or stored["content_digest"] != baseline.content_digest:
                raise CatalogStale("provider baseline content changed under an existing reference")

            for descriptor in catalog.alerts:
                cursor.execute(
                    """
                    INSERT INTO invst_evaluation.provider_alert_descriptor
                        (provider_baseline_ref, alert_ref, alert_version,
                         descriptor_digest, source_instance_ref, status, severity,
                         external_claim_json, allowed_time_start, allowed_time_end,
                         initial_entities_json, allowed_data_source_refs_json,
                         allowed_capability_refs_json, allowed_fields_json,
                         known_coverage_limits_json)
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s,
                            %s, %s, %s, %s, %s)
                    ON CONFLICT (provider_baseline_ref, alert_ref, alert_version) DO NOTHING
                    """,
                    (
                        descriptor.provider_baseline_ref,
                        descriptor.alert_ref,
                        descriptor.alert_version,
                        descriptor.descriptor_digest,
                        descriptor.source_instance_ref,
                        descriptor.status,
                        descriptor.severity,
                        Jsonb(descriptor.external_claim.model_dump(mode="json")),
                        descriptor.allowed_time_range.start,
                        descriptor.allowed_time_range.end,
                        Jsonb(
                            [item.model_dump(mode="json") for item in descriptor.initial_entities]
                        ),
                        Jsonb([str(item) for item in descriptor.allowed_data_source_refs]),
                        Jsonb(descriptor.allowed_capability_refs),
                        Jsonb(descriptor.allowed_fields),
                        Jsonb(descriptor.known_coverage_limits),
                    ),
                )
                cursor.execute(
                    """
                    SELECT descriptor_digest
                    FROM invst_evaluation.provider_alert_descriptor
                    WHERE provider_baseline_ref = %s AND alert_ref = %s AND alert_version = %s
                    """,
                    (
                        descriptor.provider_baseline_ref,
                        descriptor.alert_ref,
                        descriptor.alert_version,
                    ),
                )
                stored_descriptor = cursor.fetchone()
                if (
                    stored_descriptor is None
                    or stored_descriptor["descriptor_digest"] != descriptor.descriptor_digest
                ):
                    raise CatalogStale("provider alert changed under an existing version")

    def find_catalog_entry(self, command: StartEvaluationCommand) -> ProviderCatalogSnapshot | None:
        with self._connect() as connection, connection.cursor() as cursor:
            baseline = self._load_baseline(cursor, command.provider_baseline_ref)
            if baseline is None:
                return None
            cursor.execute(
                """
                SELECT * FROM invst_evaluation.provider_alert_descriptor
                WHERE provider_baseline_ref = %s AND alert_ref = %s
                  AND descriptor_digest = %s
                """,
                (
                    command.provider_baseline_ref,
                    command.alert_ref,
                    command.alert_descriptor_digest,
                ),
            )
            row = cursor.fetchone()
            if row is None:
                return None
            return ProviderCatalogSnapshot(baseline, (self._descriptor_from_row(row),))

    def start_evaluation(
        self,
        *,
        command: StartEvaluationCommand,
        catalog: ProviderCatalogSnapshot,
        model: ModelRuntimeConfiguration,
        forced_invalid_reasons: tuple[EvaluationInvalidReason, ...],
    ) -> EvaluationStartResult:
        descriptor = catalog.alerts[0]
        request_digest = canonical_digest(command.model_dump(mode="json", exclude_none=True))
        idempotency_digest = canonical_digest(
            ["workbench-evaluation-start", command.idempotency_key or str(new_uuid7())]
        )

        with self._connect() as connection, connection.cursor() as cursor:
            cursor.execute(
                "SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))",
                (idempotency_digest,),
            )
            cursor.execute(
                """
                SELECT evaluation_run_id, start_request_digest
                FROM invst_evaluation.evaluation_run
                WHERE start_idempotency_digest = %s
                FOR UPDATE
                """,
                (idempotency_digest,),
            )
            existing = cursor.fetchone()
            if existing is not None:
                if existing["start_request_digest"] != request_digest:
                    raise CatalogStale("idempotency key was already used with another request")
                evaluation = self._get_evaluation_sql(cursor, existing["evaluation_run_id"])
                return EvaluationStartResult(
                    evaluation=evaluation,
                    subagent_thread_id=self._subagent_thread_sql(
                        cursor, existing["evaluation_run_id"]
                    ),
                    dispatch_status=(
                        "INVALID" if evaluation.state is EvaluationRunState.INVALID else "QUEUED"
                    ),
                )

            launch = self._active_launch_configuration(
                cursor, descriptor, catalog.baseline.capability_snapshot_ref
            )
            invalid_reasons = tuple(
                dict.fromkeys(
                    [
                        *forced_invalid_reasons,
                        *model.invalid_reasons,
                        *(
                            (EvaluationInvalidReason.BASELINE_UNAVAILABLE,)
                            if launch is None
                            else ()
                        ),
                    ]
                )
            )
            now = datetime.now(UTC)
            evaluation_run_id = new_uuid7()
            task_id = new_uuid7()
            case_id = new_uuid7()
            subagent_thread_id = new_uuid7()

            asset_ref, policy_ref, budget_summary = self._frozen_launch_fields(launch)
            budget_digest = canonical_digest(budget_summary)
            sampling_digest = canonical_digest(model.sampling_summary)
            configuration_payload = {
                "provider_baseline_ref": catalog.baseline.provider_baseline_ref,
                "baseline_content_digest": catalog.baseline.content_digest,
                "alert_ref": descriptor.alert_ref,
                "alert_descriptor_digest": descriptor.descriptor_digest,
                "model_provider": model.provider,
                "model_id": model.model_id,
                "model_revision": model.model_revision,
                "prompt_bundle_ref": model.prompt_bundle_ref,
                "autonomy_policy_version_ref": policy_ref,
                "asset_ref": asset_ref.model_dump(mode="json"),
                "capability_snapshot_ref": str(catalog.baseline.capability_snapshot_ref),
                "budget_config_digest": budget_digest,
                "sampling_config_digest": sampling_digest,
            }
            configuration_digest = canonical_digest(configuration_payload)
            invalid = bool(invalid_reasons)
            state = EvaluationRunState.INVALID if invalid else EvaluationRunState.RUNNING
            validity = EvaluationValidity(
                status=(
                    EvaluationValidityStatus.INVALID
                    if invalid
                    else EvaluationValidityStatus.PENDING
                ),
                provider_backed=True,
                valid_model_invocation_count=0,
                offline_fallback_used=(
                    EvaluationInvalidReason.OFFLINE_FALLBACK_ATTEMPTED in invalid_reasons
                ),
                hidden_truth_exposed=False,
                configuration_digest_matches=True,
                eligible_for_capability_metrics=False,
                reason_codes=list(invalid_reasons),
            )
            evaluation = EvaluationRun(
                evaluation_run_id=evaluation_run_id,
                task_id=task_id,
                case_id=case_id,
                provider_baseline_ref=catalog.baseline.provider_baseline_ref,
                alert_ref=descriptor.alert_ref,
                alert_descriptor_digest=descriptor.descriptor_digest,
                mode=EvaluationMode.PROVIDER_BACKED,
                model_provider=model.provider,
                model_id=model.model_id,
                model_revision=model.model_revision,
                prompt_bundle_ref=model.prompt_bundle_ref,
                autonomy_policy_version_ref=policy_ref,
                asset_ref=asset_ref,
                capability_snapshot_ref=catalog.baseline.capability_snapshot_ref,
                budget_config_digest=budget_digest,
                sampling_config_digest=sampling_digest,
                configuration_digest=configuration_digest,
                state=state,
                created_at=now,
                started_at=now,
                ended_at=now if invalid else None,
                validity=validity,
            )
            self._insert_evaluation_sql(
                cursor,
                evaluation=evaluation,
                subagent_thread_id=subagent_thread_id,
                budget_summary=budget_summary,
                sampling_summary=model.sampling_summary,
                idempotency_digest=idempotency_digest,
                request_digest=request_digest,
            )

            if invalid:
                self._enqueue_source_sql(
                    cursor,
                    evaluation_run_id=evaluation_run_id,
                    case_id=case_id,
                    kind=CaseEventKind.ERROR,
                    state_version=0,
                    subject_ref=f"evaluation:{evaluation_run_id}",
                    status_code=invalid_reasons[0].value,
                    idempotency_key=f"evaluation-invalid:{evaluation_run_id}",
                )
            else:
                assert launch is not None
                self._bootstrap_case_sql(
                    cursor,
                    evaluation=evaluation,
                    descriptor=descriptor,
                    launch=launch,
                    subagent_thread_id=subagent_thread_id,
                    request_digest=request_digest,
                )

            return EvaluationStartResult(
                evaluation=evaluation,
                subagent_thread_id=subagent_thread_id,
                dispatch_status="INVALID" if invalid else "QUEUED",
            )

    def _active_launch_configuration(
        self,
        cursor: psycopg.Cursor[Row],
        descriptor: ProviderAlertDescriptor,
        capability_snapshot_ref: UUID,
    ) -> Row | None:
        cursor.execute(
            """
            SELECT d.deployment_id, ds.data_source_instance_id, ds.capability_snapshot_id,
                   av.asset_bundle_version_id, av.version AS asset_version,
                   av.strategy_version_ref,
                   ap.autonomy_policy_version_id, ap.version AS policy_version,
                   ap.prompt_bundle_ref AS policy_prompt_bundle_ref,
                   ap.max_model_steps, ap.max_tool_calls, ap.max_tokens,
                   ap.max_wall_time_ms
            FROM invst_asset.data_source_instance ds
            JOIN invst_core.deployment d USING (deployment_id)
            JOIN invst_asset.capability_snapshot cs
              ON cs.capability_snapshot_id = ds.capability_snapshot_id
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
            WHERE ds.data_source_instance_id = %s
              AND ds.capability_snapshot_id = %s
              AND d.status = 'ACTIVE' AND ds.status = 'ACTIVE' AND cs.status = 'CURRENT'
            LIMIT 1
            """,
            (descriptor.source_instance_ref, capability_snapshot_ref),
        )
        # Both identifiers are frozen by the Provider descriptor/baseline.  There is no
        # fallback to whichever active source happens to exist at launch time.
        return cursor.fetchone()

    @staticmethod
    def _frozen_launch_fields(launch: Row | None) -> tuple[CompilerAssetRef, str, Row]:
        if launch is None:
            return (
                CompilerAssetRef(mode=AssetMode.APPROVED, version_or_digest="unavailable"),
                "unavailable",
                {"contract_version": "evaluation-budget.v1", "status": "unavailable"},
            )
        return (
            CompilerAssetRef(
                mode=AssetMode.APPROVED,
                version_or_digest=str(launch["asset_version"]),
            ),
            f"{launch['policy_version']}@{launch['autonomy_policy_version_id']}",
            {
                "contract_version": "evaluation-budget.v1",
                "max_model_steps": int(launch["max_model_steps"]),
                "max_tool_calls": int(launch["max_tool_calls"]),
                "max_tokens": int(launch["max_tokens"]),
                "max_wall_time_ms": int(launch["max_wall_time_ms"]),
            },
        )

    def _insert_evaluation_sql(
        self,
        cursor: psycopg.Cursor[Row],
        *,
        evaluation: EvaluationRun,
        subagent_thread_id: UUID,
        budget_summary: Row,
        sampling_summary: Row,
        idempotency_digest: str,
        request_digest: str,
    ) -> None:
        cursor.execute(
            """
            INSERT INTO invst_evaluation.evaluation_run
                (evaluation_run_id, task_id, case_id, subagent_thread_id,
                 provider_baseline_ref, alert_ref, alert_descriptor_digest, mode,
                 model_provider, model_id, model_revision, prompt_bundle_ref,
                 autonomy_policy_version_ref, asset_ref_json, capability_snapshot_ref,
                 budget_config_json, budget_config_digest, sampling_config_json,
                 sampling_config_digest, configuration_digest, start_idempotency_digest,
                 start_request_digest, state, created_at, started_at, ended_at)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s,
                    %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            """,
            (
                evaluation.evaluation_run_id,
                evaluation.task_id,
                evaluation.case_id,
                subagent_thread_id,
                evaluation.provider_baseline_ref,
                evaluation.alert_ref,
                evaluation.alert_descriptor_digest,
                evaluation.mode.value,
                evaluation.model_provider,
                evaluation.model_id,
                evaluation.model_revision,
                evaluation.prompt_bundle_ref,
                evaluation.autonomy_policy_version_ref,
                Jsonb(evaluation.asset_ref.model_dump(mode="json")),
                evaluation.capability_snapshot_ref,
                Jsonb(budget_summary),
                evaluation.budget_config_digest,
                Jsonb(sampling_summary),
                evaluation.sampling_config_digest,
                evaluation.configuration_digest,
                idempotency_digest,
                request_digest,
                evaluation.state.value,
                evaluation.created_at,
                evaluation.started_at,
                evaluation.ended_at,
            ),
        )
        validity = evaluation.validity
        cursor.execute(
            """
            INSERT INTO invst_evaluation.evaluation_validity
                (evaluation_run_id, status, provider_backed,
                 valid_model_invocation_count, offline_fallback_used,
                 hidden_truth_exposed, configuration_digest_matches,
                 eligible_for_capability_metrics, reason_codes_json)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
            """,
            (
                evaluation.evaluation_run_id,
                validity.status.value,
                validity.provider_backed,
                validity.valid_model_invocation_count,
                validity.offline_fallback_used,
                validity.hidden_truth_exposed,
                validity.configuration_digest_matches,
                validity.eligible_for_capability_metrics,
                Jsonb([item.value for item in validity.reason_codes]),
            ),
        )
        cursor.execute(
            """
            INSERT INTO invst_evaluation.case_event_cursor
                (case_id, evaluation_run_id, next_sequence)
            VALUES (%s, %s, 1)
            """,
            (evaluation.case_id, evaluation.evaluation_run_id),
        )

    def _bootstrap_case_sql(
        self,
        cursor: psycopg.Cursor[Row],
        *,
        evaluation: EvaluationRun,
        descriptor: ProviderAlertDescriptor,
        launch: Row,
        subagent_thread_id: UUID,
        request_digest: str,
    ) -> None:
        case_id = evaluation.case_id
        dispatch_id = new_uuid7()
        commit_id = new_uuid7()
        wakeup_id = new_uuid7()
        request = StartAlertTracingRequest(
            alert_external_ref=descriptor.alert_ref,
            alert_source_instance_id=descriptor.source_instance_ref,
            allowed_time_start=descriptor.allowed_time_range.start,
            allowed_time_end=descriptor.allowed_time_range.end,
            initial_entities=[
                InitialEntityRef.model_validate(item.model_dump(mode="json"))
                for item in descriptor.initial_entities
            ],
            user_reason=(
                f"Investigate provider alert {descriptor.alert_ref} under frozen baseline "
                f"{descriptor.provider_baseline_ref}"
            ),
        )
        tree_document = initial_investigation_tree(case_id, request).model_dump(mode="json")
        tree_digest = canonical_digest(tree_document)
        empty_digest = canonical_digest([])
        cursor.execute(
            """
            INSERT INTO invst_core.case_record
                (case_id, deployment_id, evaluation_run_id, provider_baseline_ref,
                 alert_descriptor_digest, alert_external_ref, alert_source_instance_id,
                 asset_mode, asset_bundle_version_id, candidate_id,
                 initial_capability_snapshot_id, autonomy_policy_version_id,
                 allowed_time_start, allowed_time_end, lifecycle_status, sop_phase,
                 state_version, external_action_status, current_commit_seq)
            VALUES (%s, %s, %s, %s, %s, %s, %s, 'APPROVED', %s, NULL,
                    %s, %s, %s, %s, 'CREATED', 'BOOTSTRAP', 0, 'NOT_REQUIRED', 0)
            """,
            (
                case_id,
                launch["deployment_id"],
                evaluation.evaluation_run_id,
                evaluation.provider_baseline_ref,
                evaluation.alert_descriptor_digest,
                descriptor.alert_ref,
                descriptor.source_instance_ref,
                launch["asset_bundle_version_id"],
                launch["capability_snapshot_id"],
                launch["autonomy_policy_version_id"],
                descriptor.allowed_time_range.start,
                descriptor.allowed_time_range.end,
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
                launch["deployment_id"],
                case_id,
                evaluation.task_id,
                f"workbench:{evaluation.evaluation_run_id}",
                subagent_thread_id,
                canonical_digest(["evaluation-start", evaluation.evaluation_run_id]),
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
            (
                commit_id,
                case_id,
                tree_digest,
                empty_digest,
                f"evaluation-bootstrap:{evaluation.evaluation_run_id}",
            ),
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
            (case_id, commit_id, Jsonb(tree_document), tree_digest),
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
            VALUES (%s, %s, %s, %s, %s, %s)
            """,
            (
                new_uuid7(),
                case_id,
                descriptor.external_claim.claim_type,
                descriptor.external_claim.claim_ref,
                commit_id,
                Jsonb(descriptor.external_claim.model_dump(mode="json")),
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
                wakeup_id,
                case_id,
                dispatch_id,
                descriptor.alert_ref,
                f"{case_id}:CASE_STARTED:0",
            ),
        )

    def get_evaluation(self, evaluation_run_id: UUID) -> EvaluationRun:
        with self._connect() as connection, connection.cursor() as cursor:
            return self._get_evaluation_sql(cursor, evaluation_run_id)

    def finalize_evaluation(
        self,
        *,
        case_id: UUID,
        valid_model_invocation_count: int,
        invalid_reasons: Sequence[EvaluationInvalidReason] = (),
        failed: bool = False,
        hidden_truth_exposed: bool = False,
        configuration_digest_matches: bool = True,
    ) -> EvaluationRun:
        """Seal one provider-backed run after the canonical Case has stopped."""

        reasons = list(dict.fromkeys(invalid_reasons))
        if valid_model_invocation_count <= 0 and (
            EvaluationInvalidReason.MODEL_CALL_ZERO not in reasons
        ):
            reasons.append(EvaluationInvalidReason.MODEL_CALL_ZERO)
        if hidden_truth_exposed and (EvaluationInvalidReason.HIDDEN_TRUTH_EXPOSED not in reasons):
            reasons.append(EvaluationInvalidReason.HIDDEN_TRUTH_EXPOSED)
        if not configuration_digest_matches and (
            EvaluationInvalidReason.CONFIGURATION_DRIFT not in reasons
        ):
            reasons.append(EvaluationInvalidReason.CONFIGURATION_DRIFT)
        valid = not reasons
        with self._connect() as connection, connection.cursor() as cursor:
            cursor.execute(
                """
                SELECT er.evaluation_run_id, er.state, ev.status AS validity_status
                FROM invst_evaluation.evaluation_run er
                JOIN invst_evaluation.evaluation_validity ev USING (evaluation_run_id)
                WHERE er.case_id = %s
                FOR UPDATE OF er, ev
                """,
                (case_id,),
            )
            current = cursor.fetchone()
            if current is None:
                raise EvaluationNotFound(str(case_id))
            if current["validity_status"] in {"VALID", "INVALID"}:
                return self._get_evaluation_sql(cursor, current["evaluation_run_id"])
            cursor.execute(
                """
                UPDATE invst_evaluation.evaluation_validity
                SET status = %s, valid_model_invocation_count = %s,
                    offline_fallback_used = %s, hidden_truth_exposed = %s,
                    configuration_digest_matches = %s,
                    eligible_for_capability_metrics = %s,
                    reason_codes_json = %s, updated_at = now()
                WHERE evaluation_run_id = %s AND status = 'PENDING'
                """,
                (
                    "VALID" if valid else "INVALID",
                    valid_model_invocation_count,
                    EvaluationInvalidReason.OFFLINE_FALLBACK_ATTEMPTED in reasons,
                    hidden_truth_exposed,
                    configuration_digest_matches,
                    valid,
                    Jsonb([item.value for item in reasons]),
                    current["evaluation_run_id"],
                ),
            )
            cursor.execute(
                """
                UPDATE invst_evaluation.evaluation_run
                SET state = %s, ended_at = now()
                WHERE evaluation_run_id = %s AND state = 'RUNNING'
                """,
                (
                    "TERMINAL" if valid else "FAILED" if failed else "INVALID",
                    current["evaluation_run_id"],
                ),
            )
            return self._get_evaluation_sql(cursor, current["evaluation_run_id"])

    def _get_evaluation_sql(
        self, cursor: psycopg.Cursor[Row], evaluation_run_id: UUID
    ) -> EvaluationRun:
        cursor.execute(
            """
            SELECT er.*, ev.status AS validity_status, ev.provider_backed,
                   ev.valid_model_invocation_count, ev.offline_fallback_used,
                   ev.hidden_truth_exposed, ev.configuration_digest_matches,
                   ev.eligible_for_capability_metrics, ev.reason_codes_json
            FROM invst_evaluation.evaluation_run er
            JOIN invst_evaluation.evaluation_validity ev USING (evaluation_run_id)
            WHERE er.evaluation_run_id = %s
            """,
            (evaluation_run_id,),
        )
        row = cursor.fetchone()
        if row is None:
            raise EvaluationNotFound(str(evaluation_run_id))
        validity = EvaluationValidity(
            status=row["validity_status"],
            provider_backed=row["provider_backed"],
            valid_model_invocation_count=row["valid_model_invocation_count"],
            offline_fallback_used=row["offline_fallback_used"],
            hidden_truth_exposed=row["hidden_truth_exposed"],
            configuration_digest_matches=row["configuration_digest_matches"],
            eligible_for_capability_metrics=row["eligible_for_capability_metrics"],
            reason_codes=row["reason_codes_json"],
        )
        return EvaluationRun(
            evaluation_run_id=row["evaluation_run_id"],
            task_id=row["task_id"],
            case_id=row["case_id"],
            provider_baseline_ref=row["provider_baseline_ref"],
            alert_ref=row["alert_ref"],
            alert_descriptor_digest=row["alert_descriptor_digest"],
            mode=row["mode"],
            model_provider=row["model_provider"],
            model_id=row["model_id"],
            model_revision=row["model_revision"],
            prompt_bundle_ref=row["prompt_bundle_ref"],
            autonomy_policy_version_ref=row["autonomy_policy_version_ref"],
            asset_ref=row["asset_ref_json"],
            capability_snapshot_ref=row["capability_snapshot_ref"],
            budget_config_digest=row["budget_config_digest"],
            sampling_config_digest=row["sampling_config_digest"],
            configuration_digest=row["configuration_digest"],
            state=row["state"],
            created_at=row["created_at"],
            started_at=row["started_at"],
            ended_at=row["ended_at"],
            validity=validity,
        )

    @staticmethod
    def _subagent_thread_sql(cursor: psycopg.Cursor[Row], evaluation_run_id: UUID) -> UUID:
        cursor.execute(
            """
            SELECT subagent_thread_id FROM invst_evaluation.evaluation_run
            WHERE evaluation_run_id = %s
            """,
            (evaluation_run_id,),
        )
        row = cursor.fetchone()
        if row is None:
            raise EvaluationNotFound(str(evaluation_run_id))
        return UUID(str(row["subagent_thread_id"]))

    def record_case_event(
        self,
        *,
        evaluation_run_id: UUID,
        case_id: UUID,
        kind: CaseEventKind,
        state_version: int,
        subject_ref: str,
        idempotency_key: str,
        commit_id: UUID | None = None,
        phase: str | None = None,
        lifecycle_status: str | None = None,
        related_refs: Sequence[str] = (),
        status_code: str | None = None,
        occurred_at: datetime | None = None,
    ) -> CaseEvent:
        with self._connect() as connection, connection.cursor() as cursor:
            self._enqueue_source_sql(
                cursor,
                evaluation_run_id=evaluation_run_id,
                case_id=case_id,
                kind=kind,
                state_version=state_version,
                subject_ref=subject_ref,
                idempotency_key=idempotency_key,
                commit_id=commit_id,
                phase=phase,
                lifecycle_status=lifecycle_status,
                related_refs=related_refs,
                status_code=status_code,
                occurred_at=occurred_at,
            )
            self._materialize_sources_sql(cursor, case_id)
            cursor.execute(
                """
                SELECT * FROM invst_evaluation.case_event
                WHERE case_id = %s AND idempotency_key = %s
                """,
                (case_id, idempotency_key),
            )
            return self._event_from_row(cursor.fetchone())

    def _enqueue_source_sql(
        self,
        cursor: psycopg.Cursor[Row],
        *,
        evaluation_run_id: UUID,
        case_id: UUID,
        kind: CaseEventKind,
        state_version: int,
        subject_ref: str,
        idempotency_key: str,
        commit_id: UUID | None = None,
        phase: str | None = None,
        lifecycle_status: str | None = None,
        related_refs: Sequence[str] = (),
        status_code: str | None = None,
        occurred_at: datetime | None = None,
    ) -> None:
        cursor.execute(
            """
            SELECT current_commit_id, sop_phase, lifecycle_status
            FROM invst_core.case_record
            WHERE case_id = %s AND evaluation_run_id = %s
            """,
            (case_id, evaluation_run_id),
        )
        canonical = cursor.fetchone()
        if canonical is not None:
            commit_id = commit_id or canonical["current_commit_id"]
            phase = phase or canonical["sop_phase"]
            lifecycle_status = lifecycle_status or canonical["lifecycle_status"]
        cursor.execute(
            """
            INSERT INTO invst_evaluation.case_event_source
                (evaluation_run_id, case_id, kind, occurred_at, state_version,
                 commit_id, phase, lifecycle_status, subject_ref, related_refs_json,
                 status_code, idempotency_key)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            ON CONFLICT (case_id, idempotency_key) DO NOTHING
            """,
            (
                evaluation_run_id,
                case_id,
                kind.value,
                occurred_at or datetime.now(UTC),
                state_version,
                commit_id,
                phase,
                lifecycle_status,
                subject_ref,
                Jsonb(list(related_refs)),
                status_code,
                idempotency_key,
            ),
        )

    def list_case_events(self, case_id: UUID, *, after: int, limit: int) -> list[CaseEvent]:
        with self._connect() as connection, connection.cursor() as cursor:
            self._materialize_sources_sql(cursor, case_id)
            cursor.execute(
                """
                SELECT COALESCE(max(sequence), 0) AS latest
                FROM invst_evaluation.case_event WHERE case_id = %s
                """,
                (case_id,),
            )
            latest = int(cursor.fetchone()["latest"])
            if after > latest:
                raise EventCursorError(
                    f"event cursor {after} is beyond the latest sequence {latest}"
                )
            cursor.execute(
                """
                SELECT * FROM invst_evaluation.case_event
                WHERE case_id = %s AND sequence > %s
                ORDER BY sequence
                LIMIT %s
                """,
                (case_id, after, min(max(limit, 1), 100)),
            )
            return [self._event_from_row(row) for row in cursor.fetchall()]

    def _materialize_sources_sql(self, cursor: psycopg.Cursor[Row], case_id: UUID) -> None:
        cursor.execute(
            """
            SELECT next_sequence FROM invst_evaluation.case_event_cursor
            WHERE case_id = %s FOR UPDATE
            """,
            (case_id,),
        )
        cursor_row = cursor.fetchone()
        if cursor_row is None:
            raise EvaluationNotFound(f"case {case_id} has no evaluation event cursor")
        next_sequence = int(cursor_row["next_sequence"])
        cursor.execute(
            """
            SELECT source.*
            FROM invst_evaluation.case_event_source source
            LEFT JOIN invst_evaluation.case_event event USING (source_id)
            WHERE source.case_id = %s AND event.source_id IS NULL
            ORDER BY source.source_id
            FOR UPDATE OF source
            """,
            (case_id,),
        )
        for source in cursor.fetchall():
            event_id = new_uuid7()
            digest_payload = {
                "event_id": str(event_id),
                "evaluation_run_id": str(source["evaluation_run_id"]),
                "case_id": str(case_id),
                "sequence": next_sequence,
                "kind": source["kind"],
                "occurred_at": source["occurred_at"].isoformat(),
                "state_version": source["state_version"],
                "commit_id": str(source["commit_id"]) if source["commit_id"] else None,
                "phase": source["phase"],
                "lifecycle_status": source["lifecycle_status"],
                "subject_ref": source["subject_ref"],
                "related_refs": source["related_refs_json"],
                "status_code": source["status_code"],
            }
            event_digest = canonical_digest(digest_payload)
            cursor.execute(
                """
                INSERT INTO invst_evaluation.case_event
                    (event_id, source_id, evaluation_run_id, case_id, sequence, kind,
                     occurred_at, state_version, commit_id, phase, lifecycle_status,
                     subject_ref, related_refs_json, status_code, event_digest,
                     idempotency_key)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s,
                        %s, %s, %s, %s)
                """,
                (
                    event_id,
                    source["source_id"],
                    source["evaluation_run_id"],
                    case_id,
                    next_sequence,
                    source["kind"],
                    source["occurred_at"],
                    source["state_version"],
                    source["commit_id"],
                    source["phase"],
                    source["lifecycle_status"],
                    source["subject_ref"],
                    Jsonb(source["related_refs_json"]),
                    source["status_code"],
                    event_digest,
                    source["idempotency_key"],
                ),
            )
            next_sequence += 1
        cursor.execute(
            """
            UPDATE invst_evaluation.case_event_cursor
            SET next_sequence = %s WHERE case_id = %s
            """,
            (next_sequence, case_id),
        )

    @staticmethod
    def _event_from_row(row: Row | None) -> CaseEvent:
        if row is None:
            raise EvaluationNotFound("case event does not exist")
        return CaseEvent(
            event_id=row["event_id"],
            evaluation_run_id=row["evaluation_run_id"],
            case_id=row["case_id"],
            sequence=row["sequence"],
            kind=row["kind"],
            occurred_at=row["occurred_at"],
            state_version=row["state_version"],
            commit_id=row["commit_id"],
            phase=row["phase"],
            lifecycle_status=row["lifecycle_status"],
            subject_ref=row["subject_ref"],
            related_refs=row["related_refs_json"],
            status_code=row["status_code"],
            event_digest=row["event_digest"],
        )

    def get_case_snapshot(self, case_id: UUID) -> Row:
        with self._connect() as connection, connection.cursor() as cursor:
            self._materialize_sources_sql(cursor, case_id)
            cursor.execute(
                """
                SELECT er.evaluation_run_id, er.state AS evaluation_state,
                       ce.sequence, ce.state_version, ce.commit_id, ce.phase,
                       ce.lifecycle_status
                FROM invst_evaluation.evaluation_run er
                LEFT JOIN LATERAL (
                    SELECT * FROM invst_evaluation.case_event
                    WHERE case_id = er.case_id ORDER BY sequence DESC LIMIT 1
                ) ce ON true
                WHERE er.case_id = %s
                """,
                (case_id,),
            )
            head = cursor.fetchone()
            if head is None:
                raise EvaluationNotFound(str(case_id))

            canonical = None
            tree = None
            graph = None
            report = None
            queries: list[Row] = []
            receipts: list[Row] = []
            if head["commit_id"] is not None:
                cursor.execute(
                    """
                    SELECT cc.commit_seq, tree.tree_document
                    FROM invst_core.case_commit cc
                    JOIN invst_core.investigation_tree_version tree
                      ON tree.case_id = cc.case_id AND tree.commit_id = cc.commit_id
                    WHERE cc.case_id = %s AND cc.commit_id = %s
                    """,
                    (case_id, head["commit_id"]),
                )
                tree_row = cursor.fetchone()
                if tree_row is None:
                    raise EventCursorError("EVENT_STREAM_GAP: exact commit snapshot is unavailable")
                commit_seq = int(tree_row["commit_seq"])
                tree = tree_row["tree_document"]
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
                    SELECT fact.* FROM invst_core.observed_fact fact
                    JOIN invst_core.case_commit cc ON cc.commit_id = fact.admitted_commit_id
                    WHERE fact.case_id = %s AND cc.commit_seq <= %s
                    """,
                    (case_id, commit_seq),
                )
                facts = cursor.fetchall()
                cursor.execute(
                    """
                    SELECT relation.*,
                           COALESCE(jsonb_agg(support.observed_fact_id::text)
                             FILTER (WHERE support.observed_fact_id IS NOT NULL), '[]')
                             AS support_fact_ids
                    FROM invst_core.evidence_relation relation
                    LEFT JOIN invst_core.relation_fact_support support USING (relation_id)
                    WHERE relation.case_id = %s AND relation.first_commit_seq <= %s
                    GROUP BY relation.relation_id
                    """,
                    (case_id, commit_seq),
                )
                relations = cursor.fetchall()
                graph = {
                    name: sorted(
                        json.loads(json.dumps(rows, default=str, sort_keys=True)),
                        key=canonical_digest,
                    )
                    for name, rows in (
                        ("entities", entities),
                        ("facts", facts),
                        ("relations", relations),
                    )
                }
                canonical = {
                    "state_version": head["state_version"],
                    "commit_id": head["commit_id"],
                    "phase": head["phase"],
                    "lifecycle_status": head["lifecycle_status"],
                }
                cursor.execute(
                    "SELECT report_json FROM invst_core.case_report WHERE case_id = %s",
                    (case_id,),
                )
                report_row = cursor.fetchone()
                report = report_row["report_json"] if report_row else None

                cursor.execute(
                    """
                    SELECT action.action_id, action.round_id, rr.round_no, action.state,
                           action.plan_digest, action.query_plan_json,
                           intent.intent_id, intent.client_ref,
                           intent.intent_json, intent.status AS intent_status
                    FROM invst_query.query_action action
                    JOIN invst_core.round_record rr USING (round_id)
                    LEFT JOIN invst_query.investigation_intent intent USING (intent_id)
                    WHERE action.case_id = %s
                    ORDER BY rr.round_no, action.created_at
                    """,
                    (case_id,),
                )
                query_rows = cursor.fetchall()
                cursor.execute(
                    """
                    SELECT attempt_id, action_id, attempt_no, state,
                           actual_calls, actual_rows, actual_bytes, actual_cost_units,
                           error_scope, error_code, provider_error_digest
                    FROM invst_query.query_attempt
                    WHERE action_id IN (
                        SELECT action_id FROM invst_query.query_action WHERE case_id = %s
                    )
                    ORDER BY action_id, attempt_no
                    """,
                    (case_id,),
                )
                attempts_by_action: dict[str, list[Row]] = {}
                for attempt in cursor.fetchall():
                    attempts_by_action.setdefault(str(attempt["action_id"]), []).append(attempt)
                for query in query_rows:
                    queries.append(
                        {
                            **query,
                            "attempts": attempts_by_action.get(str(query["action_id"]), []),
                        }
                    )

                cursor.execute(
                    """
                    SELECT receipt.receipt_id, receipt.attempt_id,
                           action.action_id, action.round_id, rr.round_no,
                           receipt.content_sha256, receipt.schema_fingerprint,
                           receipt.collection_scope_json, receipt.record_count,
                           receipt.byte_count, receipt.record_index_json,
                           receipt.validation_status, receipt.created_at
                    FROM invst_query.receipt receipt
                    JOIN invst_query.query_action action
                      ON action.canonical_receipt_id = receipt.receipt_id
                    JOIN invst_core.round_record rr USING (round_id)
                    WHERE receipt.case_id = %s AND receipt.validation_status = 'VALID'
                    ORDER BY rr.round_no
                    """,
                    (case_id,),
                )
                receipts = cursor.fetchall()

            return {
                "contract_version": "workbench-case-snapshot.v1",
                "evaluation_run_id": head["evaluation_run_id"],
                "case_id": case_id,
                "evaluation_state": head["evaluation_state"],
                "event_cursor": int(head["sequence"] or 0),
                "canonical": canonical,
                "tree": tree,
                "graph": graph,
                "queries": queries,
                "receipts": receipts,
                "report": report,
            }

    @staticmethod
    def _load_baseline(
        cursor: psycopg.Cursor[Row], provider_baseline_ref: str
    ) -> ProviderBaselineVersion | None:
        cursor.execute(
            """
            SELECT * FROM invst_evaluation.provider_baseline_version
            WHERE provider_baseline_ref = %s
            """,
            (provider_baseline_ref,),
        )
        row = cursor.fetchone()
        if row is None:
            return None
        return ProviderBaselineVersion(
            provider_baseline_ref=row["provider_baseline_ref"],
            provider_id=row["provider_id"],
            dataset_id=row["dataset_id"],
            dataset_version=row["dataset_version"],
            catalog_version=row["catalog_version"],
            query_contract_version=row["query_contract_version"],
            catalog_digest=row["catalog_digest"],
            capability_snapshot_ref=row["capability_snapshot_ref"],
            query_capability_refs=row["query_capability_refs"],
            scope_semantics_version=row["scope_semantics_version"],
            provenance_refs=row["provenance_refs"],
            read_only=row["read_only"],
            status=row["status"],
            content_digest=row["content_digest"],
        )

    @staticmethod
    def _descriptor_from_row(row: Row) -> ProviderAlertDescriptor:
        return ProviderAlertDescriptor.model_validate(
            {
                "provider_baseline_ref": row["provider_baseline_ref"],
                "alert_ref": row["alert_ref"],
                "alert_version": row["alert_version"],
                "descriptor_digest": row["descriptor_digest"],
                "source_instance_ref": row["source_instance_ref"],
                "status": row["status"],
                "severity": row["severity"],
                "external_claim": row["external_claim_json"],
                "allowed_time_range": {
                    "start": row["allowed_time_start"],
                    "end": row["allowed_time_end"],
                },
                "initial_entities": row["initial_entities_json"],
                "allowed_data_source_refs": row["allowed_data_source_refs_json"],
                "allowed_capability_refs": row["allowed_capability_refs_json"],
                "allowed_fields": row["allowed_fields_json"],
                "known_coverage_limits": row["known_coverage_limits_json"],
            }
        )
