"""PostgreSQL-backed, event-resumable public-dataset investigation demo."""

# ruff: noqa: RUF001

import json
import os
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from threading import RLock
from typing import Any
from uuid import UUID, uuid5

from langchain_core.language_models.chat_models import BaseChatModel

from invst.adapters.postgres import PostgresCanonicalRepository, apply_migrations
from invst.app.alert_tracing_agent import (
    AlertTracingHarness,
    DeepAgentActivationRunner,
    EphemeralRawCache,
    ModelAuditSink,
    RepositoryStateProvider,
)
from invst.app.alert_tracing_agent.runtime import ActivationRuntimeContext
from invst.app.alert_tracing_agent.tools import GatewayToolExecutor
from invst.app.supervisor import SupervisorFacade
from invst.application.ids import canonical_digest
from invst.contracts.enums import ExternalActionStatus, InvestigationResult, SopPhase
from invst.contracts.skills import (
    CaseConclusionOutput,
    EvidenceReviewOutput,
    FrontierPlanningOutput,
)
from invst.contracts.skills.planning import EntityType, PlanningDecision
from invst.contracts.tools import (
    AlertTracingReport,
    GatewayToolName,
    StartAlertTracingRequest,
)
from invst.contracts.tools.supervisor import (
    InitialEntityRef,
    ReportEntity,
    ReportPath,
    ReportRelation,
)
from invst.demo.dataset import PublicDatasetProjection, load_public_dataset
from invst.domain.evidence import (
    ConclusionVerifier,
    EntryPath,
    ProofEntity,
    ProofFact,
    ProofRelation,
)
from invst.prompts import PromptBundle
from invst.prompts.bundle import PROMPT_CONTRACT
from invst.workers.query import QueryWorker
from invst.workers.query.fakes import FakeKms

DEMO_RUNTIME_NAMESPACE = UUID("3ecbb17f-1134-46c1-816e-e9acc29e76ac")
MINIMUM_EVIDENCE_ROUNDS = 2
ROUND_SIZE = 5

MULTIROUND_DEMO_SUFFIX = """
LOCAL MULTI-ROUND DATASET DEMO (trusted host control)
- This run uses PostgreSQL canonical state, QueryAction/QueryAttempt/Receipt, durable WakeupEvent,
  and a new bounded Deep Agent Activation after every external-query barrier.
- Follow the exact action_template supplied in the trusted task or accepted Gateway response.
- In PLANNING, propose the supplied round Intent until two evidence rounds are committed; only then
  request conclusion.
- In REVIEWING, the provider returns host-validated direct observed event envelopes. Submit the
  supplied evidence_review_template; deterministic code binds and admits those direct observations.
- In CONCLUDING, submit the supplied conclusion_candidate_template. The deterministic verifier,
  not the model, decides whether the path qualifies.
- Do not return ActivationFinal until a Gateway response says YIELD, TERMINAL, or SUPERSEDED.
- A user sends one delegation message; multiple internal investigation rounds do not require more
  user messages.
""".strip()


class MultiRoundDemoPromptBundle(PromptBundle):
    """Append only demo-specific routing, without weakening the production policy."""

    def system_prompt(self, phase: SopPhase, runtime_envelope: str) -> str:
        return super().system_prompt(phase, runtime_envelope) + "\n\n" + MULTIROUND_DEMO_SUFFIX

    @classmethod
    def load(cls, path: Path = PROMPT_CONTRACT) -> "MultiRoundDemoPromptBundle":
        base = PromptBundle.load(path)
        return cls(
            version=base.version,
            core_policy=base.core_policy,
            sop=base.sop,
            phase_contracts=base.phase_contracts,
            source_digest=base.source_digest,
        )


@dataclass(frozen=True, slots=True)
class DemoApprovedFixture:
    deployment_id: UUID
    data_source_instance_id: UUID
    capability_snapshot_id: UUID
    asset_bundle_version_id: UUID
    autonomy_policy_version_id: UUID
    strategy_version_ref: str


@dataclass(frozen=True, slots=True)
class DemoInvestigationResult:
    task_id: UUID
    case_id: UUID
    report: AlertTracingReport
    activation_count: int
    committed_rounds: int
    receipts: tuple[dict[str, Any], ...]
    phase_trace: tuple[str, ...]
    model_invocations: int


class DemoFileObjectStore:
    """Ignored local immutable raw-object store used across local process restarts."""

    def __init__(self, root: Path) -> None:
        self._root = root.resolve()
        self._root.mkdir(parents=True, exist_ok=True)

    def _path(self, key: str) -> Path:
        target = (self._root / (key.replace("/", "__") + ".json")).resolve()
        if self._root not in target.parents:
            raise ValueError("demo object key escaped the configured root")
        return target

    def put_immutable(self, *, key: str, payload: bytes) -> dict[str, Any]:
        path = self._path(key)
        if path.exists():
            if path.read_bytes() != payload:
                raise ValueError("immutable demo object key collision")
        else:
            path.write_bytes(payload)
        parsed = json.loads(payload)
        return {
            "internal_object_locator": key,
            "plaintext_sha256": canonical_digest(parsed),
            "ciphertext_sha256": canonical_digest(["local-demo-envelope", payload.hex()]),
            "size_bytes": len(payload),
            "schema_fingerprint": "d" * 64,
        }

    def get_internal(self, locator: str) -> bytes:
        return self._path(locator).read_bytes()


class PublicDatasetReadonlyProvider:
    """Bounded read-only provider exposing one curated evidence slice per query round."""

    def __init__(self, dataset: PublicDatasetProjection) -> None:
        self._dataset = dataset

    def execute(self, query_plan: Mapping[str, Any]) -> list[dict[str, Any]]:
        if query_plan["read_only_proof"]["verdict"] != "VERIFIED":
            raise PermissionError("public dataset query plan is not proven read-only")
        round_no = int(query_plan["arguments"]["dataset_round"])
        if round_no not in {1, 2}:
            raise ValueError("public dataset demo exposes exactly two evidence rounds")
        start = (round_no - 1) * ROUND_SIZE
        return [self._raw_record(item) for item in self._dataset.observations[start : start + 5]]

    @staticmethod
    def _raw_record(observation: dict[str, Any]) -> dict[str, Any]:
        return {
            "observation_ref": observation["ref"],
            "timestamp": observation["timestamp"],
            "host": observation["host"],
            "event_id": observation["event_id"],
            "summary": observation["summary"],
            "details": observation["details"],
            "source": observation["source"],
            "layer": "ObservedFact",
        }


class PublicDatasetDemoGateway:
    def __init__(
        self,
        *,
        repository: PostgresCanonicalRepository,
        dataset: PublicDatasetProjection,
        object_store: DemoFileObjectStore,
        strategy_version_ref: str,
    ) -> None:
        self._repository = repository
        self._dataset = dataset
        self._object_store = object_store
        self._strategy_version_ref = strategy_version_ref
        self._raw_cache = EphemeralRawCache()
        self._last_summary: dict[UUID, str] = {}

    @property
    def raw_cache(self) -> EphemeralRawCache:
        return self._raw_cache

    def handlers(self) -> dict[str, Any]:
        return {
            GatewayToolName.GET_CASE_SNAPSHOT.value: self.get_case_snapshot,
            GatewayToolName.READ_EVIDENCE_SUBGRAPH.value: self.read_evidence_subgraph,
            GatewayToolName.READ_RAW_EVIDENCE_FRAGMENT.value: self.read_raw_fragment,
            GatewayToolName.GET_ASSET_SEMANTICS.value: self.get_asset_semantics,
            GatewayToolName.SUBMIT_INVESTIGATION_INTENTS.value: self.submit_intents,
            GatewayToolName.REQUEST_CONCLUSION.value: self.request_conclusion,
            GatewayToolName.SUBMIT_EVIDENCE_REVIEW.value: self.submit_evidence_review,
            GatewayToolName.SUBMIT_CONCLUSION_CANDIDATE.value: self.submit_conclusion,
        }

    def get_case_snapshot(
        self, payload: dict[str, Any], context: ActivationRuntimeContext
    ) -> dict[str, Any]:
        del payload
        case = dict(self._repository.case_snapshot(context.case_id))
        rounds = self._repository.committed_round_count(context.case_id)
        graph = self._repository.canonical_graph_at_commit(
            context.case_id, UUID(str(case["current_commit_id"]))
        )
        result: dict[str, Any] = {
            "data_source": "postgres_canonical",
            "case_id": str(context.case_id),
            "state_version": case["state_version"],
            "phase": case["sop_phase"],
            "commit_id": str(case["current_commit_id"]),
            "committed_evidence_rounds": rounds,
            "minimum_evidence_rounds": MINIMUM_EVIDENCE_ROUNDS,
            "external_claim": self._dataset.alert,
            "known_coverage_limits": list(self._dataset.limitations),
            "graph_counts": {
                "entities": len(graph["entities"]),
                "facts": len(graph["facts"]),
                "relations": len(graph["relations"]),
            },
        }
        if rounds < MINIMUM_EVIDENCE_ROUNDS:
            result["action_template"] = self._planning_template(context.case_id, rounds + 1)
        else:
            result["action_template"] = self._conclusion_request_template(context.case_id)
        return result

    def read_evidence_subgraph(
        self, payload: dict[str, Any], context: ActivationRuntimeContext
    ) -> dict[str, Any]:
        case = dict(self._repository.case_snapshot(context.case_id))
        graph = dict(
            self._repository.canonical_graph_at_commit(
                context.case_id, UUID(str(case["current_commit_id"]))
            )
        )
        graph["seed_entity_refs"] = payload["seed_entity_refs"]
        graph["conclusion_candidate_template"] = self._conclusion_template(context.case_id, graph)
        return graph

    def read_raw_fragment(
        self, payload: dict[str, Any], context: ActivationRuntimeContext
    ) -> dict[str, Any]:
        receipt_id = UUID(str(payload["receipt_id"]))
        receipt = next(
            item
            for item in self._repository.receipts_for_case(context.case_id)
            if item["receipt_id"] == receipt_id
        )
        records = json.loads(self._object_store.get_internal(receipt["internal_object_locator"]))
        selected: dict[str, Any] = {}
        for selector in payload["record_selectors"]:
            index = int(str(selector).split(":", maxsplit=1)[1])
            selected[str(selector)] = records[index]
        content = json.dumps(selected, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        field_digests = {
            f"{selector}:$.summary": canonical_digest(record["summary"])
            for selector, record in selected.items()
        }
        fragment = self._raw_cache.put(
            activation_id=context.activation_id,
            receipt_id=receipt_id,
            content_json_string=content,
            field_digests=field_digests,
        )
        context.pending_raw_handle = fragment.handle
        return {
            "fragment_handle": fragment.handle,
            "receipt_id": str(receipt_id),
            "content_sha256": fragment.content_sha256,
            "field_digests": field_digests,
            "record_count": len(selected),
            "truncated": False,
        }

    def get_asset_semantics(
        self, payload: dict[str, Any], context: ActivationRuntimeContext
    ) -> dict[str, Any]:
        del context
        return {
            "asset_ref": payload["asset_ref"],
            "sections": payload["sections"],
            "semantics": {
                "source": "Splunk attack_data direct Windows event envelopes",
                "fact_admission": "deterministic direct observation with Receipt binding",
            },
        }

    def submit_intents(
        self, payload: dict[str, Any], context: ActivationRuntimeContext
    ) -> dict[str, Any]:
        output = FrontierPlanningOutput.model_validate(payload)
        if output.decision is not PlanningDecision.PROPOSE_INTENTS:
            rounds = self._repository.committed_round_count(context.case_id)
            return {
                "accepted": False,
                "activation_directive": "CONTINUE",
                "error_code": "PLANNING_DECISION_TOOL_MISMATCH",
                "required_tool": GatewayToolName.REQUEST_CONCLUSION.value,
                "action_template": self._conclusion_request_template(context.case_id),
                "committed_evidence_rounds": rounds,
            }
        rounds = self._repository.committed_round_count(context.case_id)
        next_round = rounds + 1
        if next_round > MINIMUM_EVIDENCE_ROUNDS:
            raise ValueError("minimum evidence rounds are complete; request conclusion")
        case = dict(self._repository.case_snapshot(context.case_id))
        plan = self._query_plan(case, next_round)
        action = dict(
            self._repository.plan_query(
                context.activation_id,
                plan,
                expected_state_version=context.expected_state_version,
            )
        )
        state = dict(self._repository.case_snapshot(context.case_id))
        return {
            "accepted": True,
            "round_no": next_round,
            "round_id": str(action["round_id"]),
            "action_id": str(action["action_id"]),
            "state_version": state["state_version"],
            "canonical_phase": state["sop_phase"],
            "activation_directive": "YIELD",
            "reason_code": "WAITING_EXTERNAL",
        }

    def request_conclusion(
        self, payload: dict[str, Any], context: ActivationRuntimeContext
    ) -> dict[str, Any]:
        output = FrontierPlanningOutput.model_validate(payload)
        if output.decision is not PlanningDecision.REQUEST_CONCLUSION:
            rounds = self._repository.committed_round_count(context.case_id)
            return {
                "accepted": False,
                "activation_directive": "CONTINUE",
                "error_code": "MINIMUM_EVIDENCE_ROUNDS_NOT_MET",
                "required_tool": GatewayToolName.SUBMIT_INVESTIGATION_INTENTS.value,
                "minimum_evidence_rounds": MINIMUM_EVIDENCE_ROUNDS,
                "committed_evidence_rounds": rounds,
                "action_template": self._planning_template(context.case_id, rounds + 1),
            }
        rounds = self._repository.committed_round_count(context.case_id)
        if rounds < MINIMUM_EVIDENCE_ROUNDS:
            return {
                "accepted": False,
                "activation_directive": "CONTINUE",
                "error_code": "MINIMUM_EVIDENCE_ROUNDS_NOT_MET",
                "required_tool": GatewayToolName.SUBMIT_INVESTIGATION_INTENTS.value,
                "minimum_evidence_rounds": MINIMUM_EVIDENCE_ROUNDS,
                "committed_evidence_rounds": rounds,
                "action_template": self._planning_template(context.case_id, rounds + 1),
            }
        state = dict(
            self._repository.request_conclusion(
                context.activation_id,
                expected_state_version=int(context.expected_state_version or -1),
                minimum_rounds=MINIMUM_EVIDENCE_ROUNDS,
            )
        )
        graph = dict(
            self._repository.canonical_graph_at_commit(
                context.case_id, UUID(str(state["current_commit_id"]))
            )
        )
        return {
            "accepted": True,
            "state_version": state["state_version"],
            "canonical_phase": state["sop_phase"],
            "activation_directive": "CONTINUE",
            "conclusion_candidate_template": self._conclusion_template(context.case_id, graph),
        }

    def submit_evidence_review(
        self, payload: dict[str, Any], context: ActivationRuntimeContext
    ) -> dict[str, Any]:
        output = EvidenceReviewOutput.model_validate(payload)
        receipt = dict(self._repository.receipt_for_case(context.case_id))
        if receipt["receipt_id"] not in output.receipt_refs:
            selectors = [item["record_selector"] for item in receipt["record_index"]]
            return {
                "accepted": False,
                "activation_directive": "CONTINUE",
                "error_code": "CURRENT_RECEIPT_NOT_CITED",
                "evidence_review_template": self._evidence_review_template(
                    receipt["receipt_id"], selectors
                ),
            }
        graph = self._graph_delta(context.case_id, receipt)
        commit_id = self._repository.commit_round(
            activation_id=context.activation_id,
            graph=graph,
            continue_investigation=True,
            expected_state_version=context.expected_state_version,
        )
        rounds = self._repository.committed_round_count(context.case_id)
        state = dict(self._repository.case_snapshot(context.case_id))
        response: dict[str, Any] = {
            "accepted": True,
            "commit_id": str(commit_id),
            "committed_evidence_rounds": rounds,
            "state_version": state["state_version"],
            "canonical_phase": state["sop_phase"],
            "activation_directive": "CONTINUE",
            "observed_facts_admitted": len(graph["facts"]),
        }
        if rounds < MINIMUM_EVIDENCE_ROUNDS:
            response["action_template"] = self._planning_template(context.case_id, rounds + 1)
        else:
            response["action_template"] = self._conclusion_request_template(context.case_id)
        return response

    def submit_conclusion(
        self, payload: dict[str, Any], context: ActivationRuntimeContext
    ) -> dict[str, Any]:
        candidate = CaseConclusionOutput.model_validate(payload)
        case = dict(self._repository.case_snapshot(context.case_id))
        graph = dict(
            self._repository.canonical_graph_at_commit(
                context.case_id, UUID(str(case["current_commit_id"]))
            )
        )
        expected = self._conclusion_template(context.case_id, graph)
        expected_path = expected["entry_path_candidates"][0]
        supplied = candidate.entry_path_candidates[0] if candidate.entry_path_candidates else None
        supplied_entities = (
            [str(item) for item in supplied.ordered_entity_refs] if supplied is not None else []
        )
        supplied_relations = (
            [str(item) for item in supplied.ordered_relation_refs] if supplied is not None else []
        )
        if (
            supplied is None
            or supplied_entities != expected_path["ordered_entity_refs"]
            or supplied_relations != expected_path["ordered_relation_refs"]
        ):
            return {
                "accepted": False,
                "activation_directive": "CONTINUE",
                "verifier_failures": ["PATH_DOES_NOT_MATCH_CANONICAL_EVIDENCE"],
                "conclusion_candidate_template": expected,
            }
        report, proof = self._verified_report(context.case_id, graph, candidate)
        effect, _ = self._repository.enact_success(
            activation_id=context.activation_id,
            report=report,
            proof=proof,
        )
        self._repository.confirm_escalation(effect["effect_id"], "demo://no-external-side-effect")
        self._last_summary[context.case_id] = candidate.human_readable_summary
        terminal = dict(self._repository.case_snapshot(context.case_id))
        return {
            "accepted": True,
            "proof_valid": True,
            "state_version": terminal["state_version"],
            "canonical_phase": terminal["sop_phase"],
            "activation_directive": "TERMINAL",
            "reason_code": "CONCLUSION_VERIFIED",
        }

    def task_for_activation(self, case_id: UUID) -> str:
        case = dict(self._repository.case_snapshot(case_id))
        phase = SopPhase(case["sop_phase"])
        base: dict[str, Any] = {
            "objective": "Investigate Example Service through at least two evidence rounds",
            "case_id": str(case_id),
            "canonical_phase": phase.value,
            "state_version": case["state_version"],
            "committed_evidence_rounds": self._repository.committed_round_count(case_id),
            "minimum_evidence_rounds": MINIMUM_EVIDENCE_ROUNDS,
        }
        if phase is SopPhase.PLANNING:
            rounds = int(base["committed_evidence_rounds"])
            base["action_template"] = (
                self._planning_template(case_id, rounds + 1)
                if rounds < MINIMUM_EVIDENCE_ROUNDS
                else self._conclusion_request_template(case_id)
            )
        elif phase is SopPhase.REVIEWING:
            receipt = dict(self._repository.receipt_for_case(case_id))
            selectors = [item["record_selector"] for item in receipt["record_index"]]
            base["receipt_id"] = str(receipt["receipt_id"])
            base["record_selectors"] = selectors
            base["evidence_review_template"] = self._evidence_review_template(
                receipt["receipt_id"], selectors
            )
        elif phase is SopPhase.CONCLUDING:
            graph = dict(
                self._repository.canonical_graph_at_commit(
                    case_id, UUID(str(case["current_commit_id"]))
                )
            )
            base["conclusion_candidate_template"] = self._conclusion_template(case_id, graph)
        return (
            "Execute the current canonical phase. Copy the supplied template exactly into the "
            "matching Gateway semantic-action Tool. Continue from accepted Gateway responses and "
            "do not finish early. TRUSTED_DEMO_TASK="
            + json.dumps(base, ensure_ascii=False, sort_keys=True, default=str)
        )

    def _planning_template(self, case_id: UUID, round_no: int) -> dict[str, Any]:
        gap_id = uuid5(case_id, f"gap:round:{round_no}")
        relation = (
            "Establish service creation and unquoted ImagePath configuration"
            if round_no == 1
            else "Verify service start and path-prefix executable resolution under SYSTEM"
        )
        return {
            "contract_version": "frontier-planning-output.v1",
            "decision": "PROPOSE_INTENTS",
            "branch_assessments": [],
            "intents": [
                {
                    "client_ref": f"dataset-round-{round_no}",
                    "gap_ref": str(gap_id),
                    "target_entities": [
                        {
                            "entity_type": "HOST",
                            "canonical_value": "win-dc-533.attackrange.local",
                            "source_ref": "alert:new-service",
                        }
                    ],
                    "relation_or_activity": relation,
                    "time_semantics": {
                        "start": "2020-12-09T11:20:00Z",
                        "end": "2020-12-09T11:23:00Z",
                        "anchor_refs": ["alert:new-service"],
                    },
                    "expected_evidence_types": ["WINDOWS_EVENT"],
                    "reason": f"Fill the bounded public-dataset evidence gap for round {round_no}",
                    "priority": 100 - round_no,
                    "narrowing_parent_intent_ref": None,
                    "narrowing_claim": {
                        "narrowed_dimensions": [],
                        "unchanged_dimensions": ["TIME", "ENTITIES", "RESULT_SCALE"],
                    },
                }
            ],
            "conclusion_request": None,
        }

    def _conclusion_request_template(self, case_id: UUID) -> dict[str, Any]:
        return {
            "contract_version": "frontier-planning-output.v1",
            "decision": "REQUEST_CONCLUSION",
            "branch_assessments": [],
            "intents": [],
            "conclusion_request": {
                "reason": (
                    "Two bounded evidence rounds are committed and the cross-round path is testable"
                ),
                "candidate_statuses": ["SUCCEEDED", "INCONCLUSIVE"],
                "focus_gap_refs": [str(uuid5(case_id, "gap:round:2"))],
            },
        }

    @staticmethod
    def _evidence_review_template(receipt_id: UUID, selectors: list[str]) -> dict[str, Any]:
        return {
            "contract_version": "evidence-review-output.v1",
            "receipt_refs": [str(receipt_id)],
            "observation_candidates": [],
            "external_claim_candidates": [],
            "semantic_inferences": [],
            "coverage": {"reviewed_record_selectors": selectors, "skipped": []},
        }

    def _query_plan(self, case: dict[str, Any], round_no: int) -> dict[str, Any]:
        return {
            "contract_version": "compiled-query-plan.v1",
            "capability_ref": "splunk.attack_data.read_events",
            "schema_fingerprint": "d" * 64,
            "read_only_proof": {
                "declaration_ref": "dataset:apache-2.0:local-cache",
                "verdict": "VERIFIED",
            },
            "arguments": {"dataset_round": round_no},
            "collection_scope": {
                "entities": ["win-dc-533.attackrange.local", "Example Service"],
                "start": str(case["allowed_time_start"]),
                "end": str(case["allowed_time_end"]),
                "fields": ["timestamp", "host", "event_id", "summary", "details", "source"],
                "max_results": ROUND_SIZE,
            },
            "estimated_usage": {
                "calls": 1,
                "rows": ROUND_SIZE,
                "bytes": 65536,
                "cost_units": 0,
            },
        }

    def _graph_delta(self, case_id: UUID, receipt: dict[str, Any]) -> dict[str, list[Any]]:
        round_no = int(receipt["round_no"])
        observations = self._dataset.observations[
            (round_no - 1) * ROUND_SIZE : round_no * ROUND_SIZE
        ]
        case = dict(self._repository.case_snapshot(case_id))
        facts: list[dict[str, Any]] = []
        for index, observation in enumerate(observations):
            facts.append(
                {
                    "fact_id": self._fact_id(case_id, observation["ref"]),
                    "case_id": case_id,
                    "fact_type": (
                        "PROCESS_EVENT"
                        if observation["ref"].startswith("fact:sysmon")
                        else "OTHER_OBSERVED_EVENT"
                    ),
                    "event_time": self._event_time(observation["timestamp"]),
                    "normalized_payload": {
                        "observation_ref": observation["ref"],
                        "host": observation["host"],
                        "event_id": observation["event_id"],
                        "summary": observation["summary"],
                        "details": observation["details"],
                        "source": observation["source"],
                    },
                    "receipt_id": receipt["receipt_id"],
                    "asset_source_mode": receipt["asset_source_mode"],
                    "asset_source_ref": receipt["asset_version_or_candidate_digest"],
                    "binding": {
                        "binding_index": 0,
                        "field_name": "summary",
                        "receipt_id": receipt["receipt_id"],
                        "record_selector": f"record:{index}",
                        "field_path": "$.summary",
                        "raw_value_digest": canonical_digest(observation["summary"]),
                    },
                }
            )
        relation_specs = (
            [
                ("process:cmd-4420", "file:windows-service", "WROTE", "fact:sysmon:8399"),
            ]
            if round_no == 1
            else [
                (
                    "file:windows-service",
                    "process:program-3612",
                    "RESOLVED_TO",
                    "fact:sysmon:8433",
                ),
                (
                    "process:program-3612",
                    "account:system",
                    "AUTHENTICATED_AS",
                    "fact:sysmon:8433",
                ),
            ]
        )
        entity_refs = {item for spec in relation_specs for item in spec[:2]}
        node_by_ref = {node["ref"]: node for node in self._dataset.nodes}
        type_map = {"FILE": "FILE", "PROCESS": "PROCESS", "ACCOUNT": "ACCOUNT"}
        entities = [
            {
                "entity_id": self._entity_id(case_id, ref),
                "case_id": case_id,
                "deployment_id": case["deployment_id"],
                "entity_type": type_map[node_by_ref[ref]["type"]],
                "display_value": node_by_ref[ref]["label"],
                "canonical_key_digest": canonical_digest(
                    [node_by_ref[ref]["type"], node_by_ref[ref]["label"]]
                ),
            }
            for ref in sorted(entity_refs)
        ]
        relations = [
            {
                "relation_id": self._relation_id(case_id, source, target, relation_type),
                "case_id": case_id,
                "from_entity_id": self._entity_id(case_id, source),
                "to_entity_id": self._entity_id(case_id, target),
                "relation_type": relation_type,
                "support_fact_id": self._fact_id(case_id, fact_ref),
            }
            for source, target, relation_type, fact_ref in relation_specs
        ]
        return {"entities": entities, "facts": facts, "relations": relations}

    def _conclusion_template(self, case_id: UUID, graph: dict[str, Any]) -> dict[str, Any]:
        del graph
        entity_refs = [
            "process:cmd-4420",
            "file:windows-service",
            "process:program-3612",
            "account:system",
        ]
        relation_specs = [
            ("process:cmd-4420", "file:windows-service", "WROTE"),
            ("file:windows-service", "process:program-3612", "RESOLVED_TO"),
            ("process:program-3612", "account:system", "AUTHENTICATED_AS"),
        ]
        fact_refs = ["fact:sysmon:8399", "fact:sysmon:8433", "fact:sysmon:8433"]
        receipts = [str(item["receipt_id"]) for item in self._repository.receipts_for_case(case_id)]
        path_ref = "path:example-service-unquoted-resolution"
        return {
            "contract_version": "case-conclusion-output.v1",
            "recommended_terminal": "SUCCEEDED",
            "strategy_version_ref": self._strategy_version_ref,
            "entry_path_candidates": [
                {
                    "path_ref": path_ref,
                    "ordered_entity_refs": [
                        str(self._entity_id(case_id, ref)) for ref in entity_refs
                    ],
                    "ordered_relation_refs": [
                        str(self._relation_id(case_id, *spec)) for spec in relation_specs
                    ],
                    "observed_fact_refs": [str(self._fact_id(case_id, ref)) for ref in fact_refs],
                    "receipt_refs": receipts,
                    "alert_link_refs": ["alert:new-service"],
                    "entry_entity_ref": str(self._entity_id(case_id, entity_refs[0])),
                    "target_entity_refs": [str(self._entity_id(case_id, entity_refs[-1]))],
                    "ranking_factors": {
                        "evidence_completeness": "HIGH",
                        "alert_relevance": "HIGH",
                        "explanatory_power": "HIGH",
                    },
                    "limitations": list(self._dataset.limitations),
                }
            ],
            "recommended_primary_path_ref": path_ref,
            "excluded_branches": [],
            "remaining_gaps": [
                {
                    "gap_ref": str(uuid5(case_id, "gap:initial-access")),
                    "description": "No network perimeter or initial-access telemetry is present",
                    "verifiable": False,
                }
            ],
            "block_reason": {"scope": None, "code": None, "refs": []},
            "human_readable_summary": (
                "Two Receipt-backed evidence rounds establish that cmd.exe wrote the service file, "
                "the unquoted path resolved to C:\\program.exe, and that process ran as SYSTEM. "
                "The attack-range data cannot prove a real intrusion or initial-access origin."
            ),
        }

    def _verified_report(
        self,
        case_id: UUID,
        graph: dict[str, Any],
        candidate: CaseConclusionOutput,
    ) -> tuple[AlertTracingReport, dict[str, Any]]:
        case = dict(self._repository.case_snapshot(case_id))
        entities = {
            UUID(str(row["entity_id"])): ProofEntity(
                UUID(str(row["entity_id"])),
                UUID(str(row["deployment_id"])),
                str(row["entity_type"]),
                str(row["display_value"]),
            )
            for row in graph["entities"]
        }
        facts = {
            UUID(str(row["fact_id"])): ProofFact(
                UUID(str(row["fact_id"])),
                UUID(str(row["case_id"])),
                UUID(str(row["receipt_id"])),
                datetime.fromisoformat(str(row["event_time"])),
            )
            for row in graph["facts"]
        }
        relations = {
            UUID(str(row["relation_id"])): ProofRelation(
                UUID(str(row["relation_id"])),
                UUID(str(row["case_id"])),
                UUID(str(row["from_entity_id"])),
                UUID(str(row["to_entity_id"])),
                str(row["relation_type"]),
                UUID(str(row["support_fact_ids"][0])),
            )
            for row in graph["relations"]
        }
        selected = candidate.entry_path_candidates[0]
        path = EntryPath(tuple(selected.ordered_entity_refs), tuple(selected.ordered_relation_refs))
        receipt_ids = {
            UUID(str(item["receipt_id"])) for item in self._repository.receipts_for_case(case_id)
        }
        verification = ConclusionVerifier().verify(
            case_id=case_id,
            deployment_id=UUID(str(case["deployment_id"])),
            path=path,
            entities=entities,
            relations=relations,
            facts=facts,
            receipt_ids=receipt_ids,
            minimum_relation_count=3,
        )
        if not verification.valid:
            raise ValueError(
                f"canonical demo path failed verification: {verification.failure_codes}"
            )
        task_id = self._repository.task_status_for_case(case_id).task_id
        report_entities = [
            ReportEntity(
                entity_id=entity_id,
                entity_type=EntityType(entities[entity_id].entity_type),
                display_value=entities[entity_id].display_value,
            )
            for entity_id in path.entity_ids
        ]
        report_relations = [
            ReportRelation(
                relation_id=relation_id,
                relation_type=relations[relation_id].relation_type,
                from_entity_id=relations[relation_id].from_entity_id,
                to_entity_id=relations[relation_id].to_entity_id,
                observed_fact_ref=relations[relation_id].support_fact_id,
                receipt_ref=facts[relations[relation_id].support_fact_id].receipt_id,
            )
            for relation_id in path.relation_ids
        ]
        report = AlertTracingReport(
            task_id=task_id,
            case_id=case_id,
            result=InvestigationResult.SUCCEEDED,
            main_path=ReportPath(entities=report_entities, relations=report_relations),
            fact_refs=list(verification.observed_fact_ids),
            receipt_refs=list(verification.receipt_ids),
            missing_evidence=[item.description for item in candidate.remaining_gaps],
            strategy_version_ref=self._strategy_version_ref,
            asset_bundle_version_id=UUID(str(case["asset_bundle_version_id"])),
            external_action_status=ExternalActionStatus.PENDING,
            generated_at=datetime.now(UTC),
        )
        proof = {
            "valid": True,
            "failure_codes": [],
            "observed_fact_ids": list(verification.observed_fact_ids),
            "receipt_ids": list(verification.receipt_ids),
            "proof_digest": canonical_digest(verification),
        }
        return report, proof

    @staticmethod
    def _entity_id(case_id: UUID, ref: str) -> UUID:
        return uuid5(case_id, f"entity:{ref}")

    @staticmethod
    def _fact_id(case_id: UUID, ref: str) -> UUID:
        return uuid5(case_id, f"fact:{ref}")

    @staticmethod
    def _relation_id(case_id: UUID, source: str, target: str, relation_type: str) -> UUID:
        return uuid5(case_id, f"relation:{source}:{relation_type}:{target}")

    @staticmethod
    def _event_time(value: str) -> datetime:
        if "/" in value:
            return datetime.strptime(value, "%m/%d/%Y %I:%M:%S %p").replace(tzinfo=UTC)
        return datetime.fromisoformat(value).replace(tzinfo=UTC)


class PublicDatasetDemoRuntime:
    """Run bounded Deep Agent activations around durable PostgreSQL wakeups."""

    def __init__(
        self,
        *,
        dsn: str,
        model: BaseChatModel,
        provider_key: str,
        project_root: Path,
    ) -> None:
        apply_migrations(dsn)
        self.repository = PostgresCanonicalRepository(dsn)
        self.dataset = load_public_dataset()
        active = self.repository.active_approved_fixture()
        if active is None:
            self.fixture = self._fixture()
            self.repository.seed_approved_fixture(self.fixture)
        else:
            self.fixture = DemoApprovedFixture(
                deployment_id=UUID(str(active["deployment_id"])),
                data_source_instance_id=UUID(str(active["data_source_instance_id"])),
                capability_snapshot_id=UUID(str(active["capability_snapshot_id"])),
                asset_bundle_version_id=UUID(str(active["asset_bundle_version_id"])),
                autonomy_policy_version_id=UUID(str(active["autonomy_policy_version_id"])),
                strategy_version_ref=str(active["strategy_version_ref"]),
            )
        self.object_store = DemoFileObjectStore(project_root / ".demo" / "raw-objects")
        self.gateway = PublicDatasetDemoGateway(
            repository=self.repository,
            dataset=self.dataset,
            object_store=self.object_store,
            strategy_version_ref=self.fixture.strategy_version_ref,
        )
        self.query_worker = QueryWorker(
            self.repository,
            PublicDatasetReadonlyProvider(self.dataset),
            self.object_store,
            FakeKms(),
            owner="public-dataset-demo-worker",
        )
        self.audit_sink = ModelAuditSink()
        self.harness = AlertTracingHarness(
            model=model,
            provider_key=provider_key,
            executor=GatewayToolExecutor(self.gateway.handlers()),
            prompts=MultiRoundDemoPromptBundle.load(),
            raw_cache=self.gateway.raw_cache,
            audit_sink=self.audit_sink,
        )
        self.runner = DeepAgentActivationRunner(self.harness, self.gateway.raw_cache)
        self._lock = RLock()

    @classmethod
    def from_environment(
        cls,
        *,
        model: BaseChatModel,
        provider_key: str,
        project_root: Path,
    ) -> "PublicDatasetDemoRuntime":
        dsn = os.getenv(
            "INVST_DEMO_POSTGRES_DSN",
            "postgresql://invst:invst-dev-only@127.0.0.1:5432/invst",
        ).strip()
        if not dsn:
            raise RuntimeError("INVST_DEMO_POSTGRES_DSN cannot be empty")
        return cls(dsn=dsn, model=model, provider_key=provider_key, project_root=project_root)

    def investigate(self, *, thread_id: str, user_question: str) -> DemoInvestigationResult:
        with self._lock:
            supervisor = SupervisorFacade(
                self.repository,
                deployment_id=self.fixture.deployment_id,
                main_thread_id=f"deep-agents-ui:{thread_id}",
            )
            started = supervisor.start_alert_tracing(self._start_request(thread_id, user_question))
            trace: list[str] = []
            activation_count = 0
            for _ in range(12):
                status = supervisor.check_alert_tracing(started.task_id)
                if status.lifecycle_status.value == "TERMINAL":
                    break
                activation = self.repository.claim_next_wakeup(
                    "public-dataset-demo-scheduler", case_id=started.case_id
                )
                if activation is None:
                    barrier = self.query_worker.run_next_action()
                    if barrier is None:
                        raise RuntimeError("demo investigation has no activation or query work")
                    trace.append(f"worker:{barrier['kind']}")
                    continue
                activation_count += 1
                case = dict(self.repository.case_snapshot(started.case_id))
                if case["sop_phase"] == "BOOTSTRAP":
                    case = dict(self.repository.begin_planning(activation["activation_id"]))
                trace.append(
                    f"activation:{activation_count}:{case['sop_phase']}:v{case['state_version']}"
                )
                context = ActivationRuntimeContext(
                    case_id=started.case_id,
                    activation_id=activation["activation_id"],
                    state_provider=RepositoryStateProvider(
                        self.repository, activation_id=activation["activation_id"]
                    ),
                    model_steps_remaining=12,
                    tool_calls_remaining=16,
                    wall_time_ms_remaining=300_000,
                    expected_state_version=int(case["state_version"]),
                )
                try:
                    final = self.runner.run(
                        task=self.gateway.task_for_activation(started.case_id),
                        context=context,
                    )
                except Exception as error:
                    if type(error).__name__ not in {
                        "APITimeoutError",
                        "ConnectTimeout",
                        "ReadTimeout",
                        "ValidationError",
                    }:
                        raise
                    retry = self.repository.yield_activation_for_retry(
                        activation["activation_id"], error_code=type(error).__name__
                    )
                    trace.append(f"activation-retry:{retry['kind']}:{type(error).__name__}")
                    continue
                trace.append(f"activation-final:{final.disposition.value}:{final.reason_code}")
                while True:
                    barrier = self.query_worker.run_next_action()
                    if barrier is None:
                        break
                    trace.append(f"worker:{barrier['kind']}")
            else:
                raise TimeoutError("public dataset investigation exceeded bounded scheduler steps")
            report = supervisor.get_alert_tracing_report(started.task_id)
            receipts = tuple(
                dict(item) for item in self.repository.receipts_for_case(started.case_id)
            )
            return DemoInvestigationResult(
                task_id=started.task_id,
                case_id=started.case_id,
                report=report,
                activation_count=activation_count,
                committed_rounds=self.repository.committed_round_count(started.case_id),
                receipts=receipts,
                phase_trace=tuple(trace),
                model_invocations=len(
                    [item for item in self.audit_sink.records() if item.case_id == started.case_id]
                ),
            )

    def ui_files(self, result: DemoInvestigationResult) -> dict[str, str]:
        files = self.dataset.ui_files()
        files["/investigation/multiround-trace.json"] = json.dumps(
            {
                "task_id": str(result.task_id),
                "case_id": str(result.case_id),
                "activation_count": result.activation_count,
                "committed_rounds": result.committed_rounds,
                "receipt_ids": [str(item["receipt_id"]) for item in result.receipts],
                "phase_trace": result.phase_trace,
                "model_invocations": result.model_invocations,
            },
            ensure_ascii=False,
            indent=2,
        )
        return files

    @staticmethod
    def format_report(result: DemoInvestigationResult) -> str:
        report = result.report
        entity_chain = " → ".join(item.display_value for item in report.main_path.entities)
        relation_chain = " → ".join(item.relation_type for item in report.main_path.relations)
        return (
            "## 多轮调查完成\n\n"
            f"- Task：`{result.task_id}`\n"
            f"- Case：`{result.case_id}`\n"
            f"- Deep Agent Activations：**{result.activation_count}**\n"
            f"- 已提交证据轮次：**{result.committed_rounds}**\n"
            f"- Query Receipts：**{len(result.receipts)}**\n"
            f"- 真实模型调用：**{result.model_invocations}**\n\n"
            "### 跨轮证据链\n\n"
            f"`{entity_chain}`\n\n"
            f"关系：`{relation_chain}`\n\n"
            "第一轮证明 `cmd.exe` 写入带空格的服务文件路径；第二轮证明未加引号路径解析到 "
            "`C:\\program.exe`，并以 `SYSTEM` 身份运行。每条关键关系都绑定 PostgreSQL 中的 "
            "ObservedFact 和 Receipt。\n\n"
            "### 证据边界\n\n"
            "上游告警与 ATT&CK 标签仍是 ExternalClaim；路径解释由确定性图验证支持，但该公开 "
            "attack-range 数据不能证明真实入侵、初始访问来源、攻击者归属或长期持久化。"
        )

    @staticmethod
    def _fixture() -> DemoApprovedFixture:
        return DemoApprovedFixture(
            deployment_id=uuid5(DEMO_RUNTIME_NAMESPACE, "deployment"),
            data_source_instance_id=uuid5(DEMO_RUNTIME_NAMESPACE, "data-source"),
            capability_snapshot_id=uuid5(DEMO_RUNTIME_NAMESPACE, "capability"),
            asset_bundle_version_id=uuid5(DEMO_RUNTIME_NAMESPACE, "asset"),
            autonomy_policy_version_id=uuid5(DEMO_RUNTIME_NAMESPACE, "autonomy"),
            strategy_version_ref="public-dataset-two-round-v1",
        )

    def _start_request(self, thread_id: str, user_question: str) -> StartAlertTracingRequest:
        return StartAlertTracingRequest(
            alert_external_ref=f"splunk-example-service:{thread_id}",
            alert_source_instance_id=self.fixture.data_source_instance_id,
            allowed_time_start=datetime(2020, 12, 9, 11, 20, tzinfo=UTC),
            allowed_time_end=datetime(2020, 12, 9, 11, 23, tzinfo=UTC),
            initial_entities=[
                InitialEntityRef(
                    entity_type=EntityType.HOST,
                    canonical_value="win-dc-533.attackrange.local",
                    source_ref="alert:new-service",
                )
            ],
            user_reason=user_question[:4000],
        )
