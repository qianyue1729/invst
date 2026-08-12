"""State-aware deterministic Gateway use cases for the T-002 fake semantic driver."""

import json
from collections.abc import Mapping
from datetime import datetime
from typing import Any
from uuid import UUID

from invst.adapters.alerting import FakeAlertEscalationAdapter
from invst.application.ids import canonical_digest, new_uuid7
from invst.application.ports import CanonicalRepository
from invst.contracts.enums import ErrorScope, ExternalActionStatus, InvestigationResult
from invst.contracts.skills.planning import EntityType
from invst.contracts.tools import AlertTracingReport
from invst.contracts.tools.supervisor import ReportEntity, ReportPath, ReportRelation
from invst.domain.evidence import (
    ConclusionVerifier,
    EntryPath,
    ProofEntity,
    ProofFact,
    ProofRelation,
)
from invst.domain.failure import DomainFailure
from invst.release import AutoEscalationGate
from invst.workers.query.fakes import FakeIntentCompiler, FakeObjectStore


class GatewayService:
    def __init__(
        self,
        repository: CanonicalRepository,
        compiler: FakeIntentCompiler,
        object_store: FakeObjectStore,
        alert_adapter: FakeAlertEscalationAdapter,
        auto_escalation_gate: AutoEscalationGate,
        *,
        strategy_version_ref: str,
        query_budget_limits: Mapping[str, int] | None = None,
    ) -> None:
        self._repository = repository
        self._compiler = compiler
        self._object_store = object_store
        self._alert_adapter = alert_adapter
        self._auto_escalation_gate = auto_escalation_gate
        self._strategy_version_ref = strategy_version_ref
        self._query_budget_limits = dict(query_budget_limits or {}) or None
        self._verifier = ConclusionVerifier()

    def plan_initial_query(self, activation_id: UUID, case_id: UUID) -> None:
        case = self._repository.case_snapshot(case_id)
        plan = self._compiler.compile_entry_path(case)
        self._repository.plan_query(
            activation_id,
            plan,
            budget_limits=self._query_budget_limits,
        )

    def review_commit_and_conclude(self, activation_id: UUID, case_id: UUID) -> None:
        case = self._repository.case_snapshot(case_id)
        receipt = self._repository.receipt_for_case(case_id)
        records = json.loads(
            self._object_store.get_internal(receipt["internal_object_locator"]).decode()
        )
        graph = self._normalize_fixture(case, receipt, records)
        self._repository.commit_round(activation_id=activation_id, graph=graph)
        proof, report = self._verify_and_report(case_id, graph, receipt)
        if not self._auto_escalation_gate.allows(
            asset_mode=str(case["asset_mode"]),
            asset_bundle_version_id=case.get("asset_bundle_version_id"),
            asset_status="APPROVED",
            proof_valid=bool(proof["valid"]),
        ):
            raise DomainFailure(
                ErrorScope.CASE_SCOPED,
                "AUTO_ESCALATION_NOT_ALLOWED",
                "External escalation is disabled or the pinned asset is not allowlisted",
            )
        effect, created = self._repository.enact_success(
            activation_id=activation_id,
            report=report,
            proof=proof,
        )
        if created or effect["state"] == "PENDING":
            current = self._repository.case_snapshot(case_id)
            provider_ref = self._alert_adapter.escalate_alert(
                alert_external_ref=current["alert_external_ref"],
                idempotency_key=effect["external_idempotency_key"],
            )
            self._repository.confirm_escalation(effect["effect_id"], provider_ref)

    def _normalize_fixture(
        self,
        case: Mapping[str, Any],
        receipt: Mapping[str, Any],
        records: list[dict[str, str]],
    ) -> dict[str, list[dict[str, Any]]]:
        entity_by_value: dict[str, dict[str, Any]] = {}
        facts: list[dict[str, Any]] = []
        relations: list[dict[str, Any]] = []
        for index, record in enumerate(records):
            for side in ("source", "destination"):
                value = record[side]
                entity_by_value.setdefault(
                    value,
                    {
                        "entity_id": new_uuid7(),
                        "case_id": case["case_id"],
                        "deployment_id": case["deployment_id"],
                        "entity_type": record[f"{side}_type"],
                        "display_value": value,
                        "canonical_key_digest": canonical_digest([record[f"{side}_type"], value]),
                        "first_commit_seq": case["current_commit_seq"] + 1,
                    },
                )
            fact_id = new_uuid7()
            fact = {
                "fact_id": fact_id,
                "case_id": case["case_id"],
                "fact_type": "NETWORK_EVENT",
                "event_time": datetime.fromisoformat(record["timestamp"].replace("Z", "+00:00")),
                "normalized_payload": {
                    "source": record["source"],
                    "destination": record["destination"],
                    "activity": record["activity"],
                },
                "receipt_id": receipt["receipt_id"],
                "asset_source_mode": case["asset_mode"],
                "asset_source_ref": (
                    str(case["asset_bundle_version_id"])
                    if case["asset_mode"] == "APPROVED"
                    else str(case["candidate_digest"])
                ),
                "binding": {
                    "binding_index": 0,
                    "field_name": "event_time",
                    "receipt_id": receipt["receipt_id"],
                    "record_selector": f"record:{index}",
                    "field_path": "$.timestamp",
                    "raw_value_digest": canonical_digest(record["timestamp"]),
                },
            }
            facts.append(fact)
            relations.append(
                {
                    "relation_id": new_uuid7(),
                    "case_id": case["case_id"],
                    "from_entity_id": entity_by_value[record["source"]]["entity_id"],
                    "to_entity_id": entity_by_value[record["destination"]]["entity_id"],
                    "relation_type": "COMMUNICATED_WITH",
                    "support_fact_id": fact_id,
                    "first_commit_seq": case["current_commit_seq"] + 1,
                }
            )
        ordered_entities = [
            entity_by_value["203.0.113.9"],
            entity_by_value["host-a"],
            entity_by_value["host-b"],
        ]
        return {"entities": ordered_entities, "facts": facts, "relations": relations}

    def _verify_and_report(
        self,
        case_id: UUID,
        graph: dict[str, list[dict[str, Any]]],
        receipt: Mapping[str, Any],
    ) -> tuple[dict[str, Any], AlertTracingReport]:
        current = self._repository.case_snapshot(case_id)
        entities = {
            row["entity_id"]: ProofEntity(
                entity_id=row["entity_id"],
                deployment_id=row["deployment_id"],
                entity_type=row["entity_type"],
                display_value=row["display_value"],
            )
            for row in graph["entities"]
        }
        facts = {
            row["fact_id"]: ProofFact(
                fact_id=row["fact_id"],
                case_id=row["case_id"],
                receipt_id=row["receipt_id"],
                event_time=row["event_time"],
            )
            for row in graph["facts"]
        }
        relations = {
            row["relation_id"]: ProofRelation(
                relation_id=row["relation_id"],
                case_id=row["case_id"],
                from_entity_id=row["from_entity_id"],
                to_entity_id=row["to_entity_id"],
                relation_type=row["relation_type"],
                support_fact_id=row["support_fact_id"],
            )
            for row in graph["relations"]
        }
        path = EntryPath(tuple(entities), tuple(relations))
        verification = self._verifier.verify(
            case_id=case_id,
            deployment_id=current["deployment_id"],
            path=path,
            entities=entities,
            relations=relations,
            facts=facts,
            receipt_ids={receipt["receipt_id"]},
        )
        dispatch_task_id = self._repository.task_status_for_case(case_id).task_id
        report_entities = [
            ReportEntity(
                entity_id=item.entity_id,
                entity_type=EntityType(item.entity_type),
                display_value=item.display_value,
            )
            for item in entities.values()
        ]
        report_relations = [
            ReportRelation(
                relation_id=relation.relation_id,
                relation_type=relation.relation_type,
                from_entity_id=relation.from_entity_id,
                to_entity_id=relation.to_entity_id,
                observed_fact_ref=relation.support_fact_id,
                receipt_ref=facts[relation.support_fact_id].receipt_id,
            )
            for relation in relations.values()
        ]
        report = AlertTracingReport(
            task_id=dispatch_task_id,
            case_id=case_id,
            result=InvestigationResult.SUCCEEDED,
            main_path=ReportPath(entities=report_entities, relations=report_relations),
            other_valid_paths=[],
            fact_refs=list(verification.observed_fact_ids),
            receipt_refs=list(verification.receipt_ids),
            excluded_branch_refs=[],
            missing_evidence=[],
            strategy_version_ref=self._strategy_version_ref,
            asset_bundle_version_id=current["asset_bundle_version_id"],
            external_action_status=ExternalActionStatus.PENDING,
            generated_at=datetime.now().astimezone(),
        )
        return (
            {
                "valid": verification.valid,
                "failure_codes": list(verification.failure_codes),
                "observed_fact_ids": list(verification.observed_fact_ids),
                "receipt_ids": list(verification.receipt_ids),
                "proof_digest": canonical_digest(verification),
            },
            report,
        )
