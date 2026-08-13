"""PostgreSQL-backed, event-resumable public-dataset investigation demo."""

import json
import os
import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from threading import RLock
from typing import Any, Literal
from uuid import UUID, uuid5

from langchain_core.language_models.chat_models import BaseChatModel

from invst.adapters.postgres import (
    PostgresBudgetLedger,
    PostgresCanonicalRepository,
    PostgresQueryBudgetController,
    apply_migrations,
)
from invst.adapters.postgres.evaluation import PostgresEvaluationRepository
from invst.app.activation_scheduler import (
    ActivationScheduler,
    BoundaryCheckpointStore,
    DeepAgentActivationProgram,
)
from invst.app.alert_tracing_agent import (
    AgentEvaluationProfile,
    AlertTracingHarness,
    DeepAgentActivationRunner,
    EphemeralRawCache,
    IntentCompilerPort,
    ModelAuditSink,
    ProviderRuntimePorts,
    RepositoryRuntimeEnvelopeBuilder,
    RepositoryStateProvider,
    load_provider_runtime_ports,
)
from invst.app.alert_tracing_agent.runtime import ActivationRuntimeContext
from invst.app.alert_tracing_agent.tools import GatewayToolExecutor
from invst.app.supervisor import SupervisorFacade
from invst.application.evaluation import (
    EvaluationService,
    ModelRuntimeConfiguration,
    ProviderCatalogSnapshot,
    StartEvaluationCommand,
)
from invst.application.ids import canonical_digest
from invst.application.ports import CanonicalRepository
from invst.contracts.autonomy import (
    EvaluationInvalidReason,
    EvaluationRunState,
    FrozenProviderQueryPlan,
    IntentCompilationResult,
    ProviderAlertDescriptor,
    ProviderBaselineVersion,
)
from invst.contracts.compiler import (
    CompiledQueryPlan,
    CompilerAssetRef,
    IntentCompilerRequest,
    IntentCompilerResponse,
    IntentRefinementFeedback,
    ParentIntentFeedback,
)
from invst.contracts.enums import AssetMode, ExternalActionStatus, InvestigationResult, SopPhase
from invst.contracts.skills import (
    CaseConclusionOutput,
    EvidenceReviewOutput,
    FrontierPlanningOutput,
)
from invst.contracts.skills.common import AssetContext
from invst.contracts.skills.planning import EntityType, PlanningDecision
from invst.contracts.tools import (
    GATEWAY_TOOLS_BY_PHASE,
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
from invst.demo.dataset import (
    PublicDatasetProjection,
    load_dedale_post_run_truth,
    load_public_dataset,
)
from invst.demo.dedale import (
    DEDALE_SCENARIO_ID,
    DedaleFieldQuery,
    query_dedale_partitions,
)
from invst.domain.evidence import (
    ConclusionVerifier,
    EntryPath,
    ProofEntity,
    ProofFact,
    ProofRelation,
)
from invst.domain.query import BudgetResource
from invst.prompts import (
    OFFLINE_REGRESSION_SUFFIX,
    PROVIDER_AUTONOMY_SUFFIX,
    PromptBundle,
)
from invst.prompts.bundle import PROMPT_CONTRACT
from invst.workers.query import QueryExecutionResult, QueryWorker
from invst.workers.query.fakes import FakeKms

DEMO_RUNTIME_NAMESPACE = UUID("3ecbb17f-1134-46c1-816e-e9acc29e76ac")
DEFAULT_MAX_SCHEDULER_STEPS = 40
RETRYABLE_MODEL_ERROR_NAMES = frozenset(
    {
        "ActivationFinalMissing",
        "APIConnectionError",
        "APITimeoutError",
        "ConnectError",
        "ConnectTimeout",
        "InternalServerError",
        "RateLimitError",
        "ReadError",
        "ReadTimeout",
        "ValidationError",
    }
)

MULTIROUND_DEMO_SUFFIX = """
LOCAL UNKNOWN-EVIDENCE DATASET DEMO (trusted host control)
- This run uses PostgreSQL canonical state, QueryAction/QueryAttempt/Receipt, durable WakeupEvent,
  and a new bounded Deep Agent Activation after every external-query barrier.
- The Host never supplies an Intent, evidence candidate, path, summary, or conclusion template.
- In PLANNING, inspect canonical state and formulate the next best evidence Intent. The
  deterministic compiler selects a bounded read-only capability from that Intent; it does not
  choose the answer.
- In REVIEWING, read the current Receipt's raw selectors, then submit candidates whose RawBindings
  exactly cite returned selectors, field paths, and digests. Unbound candidates are rejected.
- In CONCLUDING, inspect the canonical evidence subgraph and independently select a connected path.
  The deterministic verifier checks provenance and graph connectivity; hidden truth is used only by
  the post-run model evaluation and is never included in prompts or Gateway responses.
- Do not return ActivationFinal until a Gateway response says YIELD, TERMINAL, or SUPERSEDED.
- A user sends one delegation message; multiple internal investigation rounds do not require more
  user messages.
""".strip()


@dataclass(frozen=True, slots=True)
class MultiRoundDemoPromptBundle(PromptBundle):
    """Append only demo-specific routing, without weakening the production policy."""

    provider_backed: bool = False

    def system_prompt(self, phase: SopPhase, runtime_envelope: str) -> str:
        base = PromptBundle.system_prompt(self, phase, runtime_envelope)
        if self.provider_backed:
            return "\n\n".join((base, PROVIDER_AUTONOMY_SUFFIX))
        return "\n\n".join((base, MULTIROUND_DEMO_SUFFIX, OFFLINE_REGRESSION_SUFFIX))

    @classmethod
    def load(
        cls, path: Path = PROMPT_CONTRACT, *, provider_backed: bool = False
    ) -> "MultiRoundDemoPromptBundle":
        base = PromptBundle.load(path)
        return cls(
            version=base.version,
            core_policy=base.core_policy,
            sop=base.sop,
            phase_contracts=base.phase_contracts,
            source_digest=base.source_digest,
            provider_backed=provider_backed,
        )


@dataclass(frozen=True, slots=True)
class DemoApprovedFixture:
    deployment_id: UUID
    data_source_instance_id: UUID
    capability_snapshot_id: UUID
    asset_bundle_version_id: UUID
    autonomy_policy_version_id: UUID
    strategy_version_ref: str
    max_model_steps: int = 12
    max_tool_calls: int = 16
    max_tokens: int = 10_000
    max_wall_time_ms: int = 120_000


@dataclass(frozen=True, slots=True)
class _PinnedEvaluationCatalog:
    baseline: ProviderBaselineVersion
    descriptor: ProviderAlertDescriptor

    def read_catalog(self, identity: Any) -> ProviderCatalogSnapshot:
        if identity.source_instance_ref != self.descriptor.source_instance_ref:
            raise RuntimeError("active data source does not match the pinned Provider alert")
        if identity.capability_snapshot_ref != self.baseline.capability_snapshot_ref:
            raise RuntimeError("active capability snapshot does not match the Provider baseline")
        return ProviderCatalogSnapshot(self.baseline, (self.descriptor,))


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
    model_evaluation: dict[str, Any]


DemoNextStep = Literal["activation", "worker", "finalize"]


@dataclass(frozen=True, slots=True)
class DemoInvestigationStart:
    task_id: UUID
    case_id: UUID
    next_step: DemoNextStep
    evaluation_run_id: UUID | None = None


@dataclass(frozen=True, slots=True)
class DemoActivationProgress:
    activation_id: UUID
    activation_no: int
    input_phase: str
    output_phase: str
    state_version: int
    disposition: str
    reason_code: str
    committed_rounds: int
    receipt_count: int
    next_step: DemoNextStep
    trace: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class DemoWorkerProgress:
    round_no: int
    round_id: UUID
    action_id: UUID
    attempt_id: UUID
    receipt_id: UUID
    record_count: int
    wakeup_kind: str
    state_version: int
    next_step: DemoNextStep
    trace: tuple[str, ...]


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


class OfflineRegressionReadonlyFixture:
    """Isolated read-only dataset fixture retained for protocol regression.

    It is not wired into provider-backed evaluation and is never eligible for capability
    metrics. The ``provider_backed`` switch remains only for pre-v0.4 fixture contract tests;
    live Provider execution is supplied through ``ReadonlyProviderPort``.
    """

    def __init__(self, dataset: PublicDatasetProjection, *, provider_backed: bool = False) -> None:
        self._dataset = dataset
        self._provider_backed = provider_backed
        self._scan_history: list[dict[str, Any]] = []

    @property
    def scan_history(self) -> tuple[dict[str, Any], ...]:
        return tuple(dict(item) for item in self._scan_history)

    def execute(self, query_plan: Mapping[str, Any]) -> QueryExecutionResult:
        if query_plan["read_only_proof"]["verdict"] != "VERIFIED":
            raise PermissionError("public dataset query plan is not proven read-only")
        if self._dataset.provenance["id"] == DEDALE_SCENARIO_ID:
            return self._execute_dedale_field_query(query_plan)
        if self._provider_backed:
            return self._execute_intent_query(query_plan)
        round_no = int(query_plan["arguments"]["dataset_round"])
        frontier = self._frontier(round_no)
        observations = self._observations(frontier)
        records = [self._raw_record(item) for item in observations]
        return QueryExecutionResult(
            records=records,
            actual_cost_units=1,
        )

    def _execute_dedale_field_query(self, query_plan: Mapping[str, Any]) -> QueryExecutionResult:
        arguments = query_plan["arguments"]
        raw_query = arguments.get("field_query")
        if not isinstance(raw_query, Mapping):
            raise ValueError("DEDALE Provider requires arguments.field_query")
        scope = query_plan["collection_scope"]
        manifest_path = Path(str(self._dataset.provenance["partition_manifest"]))

        def values(name: str) -> tuple[str, ...]:
            value = raw_query.get(name, ())
            if not isinstance(value, (list, tuple)):
                raise ValueError(f"DEDALE field query {name} must be a list")
            return tuple(str(item) for item in value if str(item).strip())

        query = DedaleFieldQuery(
            sources=values("sources"),
            start=str(raw_query.get("start") or scope["start"]),
            end=str(raw_query.get("end") or scope["end"]),
            hosts=values("hosts"),
            ips=values("ips"),
            processes=values("processes"),
            usernames=values("usernames"),
            event_types=values("event_types"),
            text_terms=values("text_terms"),
            partition_hosts=values("partition_hosts"),
            exclude_observation_refs=tuple(
                str(item) for item in arguments.get("exclude_observation_refs", [])
            ),
            max_results=int(raw_query.get("max_results") or scope["max_results"]),
            max_compressed_bytes=int(raw_query.get("max_compressed_bytes", _dedale_scan_limit())),
        )
        records, metrics = query_dedale_partitions(manifest_path.parent.parent, query)
        history = {
            "case_id": str(arguments.get("case_id", "")),
            "canonical_round": int(arguments.get("canonical_round", 0)),
            "query_ref": str(arguments.get("query_ref", "")),
            **metrics,
        }
        self._scan_history.append(history)
        for record in records:
            details = record.get("details", {})
            if not isinstance(details, dict):
                details = {"raw_details": details}
            record["details"] = {**details, "query_execution": metrics}
        scanned_bytes = int(metrics["compressed_bytes_scanned"])
        return QueryExecutionResult(
            records=records,
            actual_cost_units=max(1, (scanned_bytes + 8_388_607) // 8_388_608),
            scanned_rows=int(metrics["rows_scanned"]),
            scanned_bytes=scanned_bytes,
        )

    def _execute_intent_query(self, query_plan: Mapping[str, Any]) -> QueryExecutionResult:
        """Search authorized observations from Intent terms, without a path fallback."""

        arguments = query_plan["arguments"]
        intent_query = arguments.get("intent_query")
        if not isinstance(intent_query, Mapping):
            raise ValueError("provider-backed query requires arguments.intent_query")
        excluded = {str(item) for item in arguments.get("exclude_observation_refs", [])}
        scope = query_plan["collection_scope"]
        start = _parse_event_time(str(scope["start"]))
        end = _parse_event_time(str(scope["end"]))
        max_results = max(0, int(scope["max_results"]))
        terms = self._query_terms(intent_query)
        targets = [
            str(item.get("canonical_value", "")).strip().lower()
            for item in intent_query.get("target_entities", [])
            if isinstance(item, Mapping) and str(item.get("canonical_value", "")).strip()
        ]
        scored: list[tuple[int, str, str, dict[str, Any]]] = []
        for observation in self._dataset.observations:
            if str(observation["ref"]) in excluded:
                continue
            timestamp = _parse_event_time(str(observation["timestamp"]))
            if timestamp < start or timestamp > end:
                continue
            record = self._raw_record(observation, sanitize=True)
            searchable = json.dumps(record, ensure_ascii=False, sort_keys=True).lower()
            target_score = sum(5 for target in targets if target in searchable)
            term_score = sum(1 for term in terms if term in searchable)
            score = target_score + term_score
            if score > 0:
                scored.append(
                    (score, str(observation["timestamp"]), str(observation["ref"]), record)
                )
        scored.sort(key=lambda item: (-item[0], item[1], item[2]))
        records = [item[3] for item in scored[:max_results]]
        self._scan_history.append(
            {
                "case_id": str(arguments.get("case_id", "")),
                "canonical_round": int(arguments.get("canonical_round", 0)),
                "intent_ref": str(intent_query.get("client_ref", "")),
                "query_terms": sorted(terms),
                "excluded_observation_count": len(excluded),
                "matched_observation_refs": [item["observation_ref"] for item in records],
            }
        )
        return QueryExecutionResult(
            records=records,
            actual_cost_units=1,
            scanned_rows=len(self._dataset.observations),
            scanned_bytes=len(json.dumps(self._dataset.observations, ensure_ascii=False)),
        )

    @staticmethod
    def _query_terms(intent_query: Mapping[str, Any]) -> set[str]:
        text = json.dumps(intent_query, ensure_ascii=False, sort_keys=True).lower()
        stop_terms = {
            "activity",
            "canonical",
            "direct",
            "evidence",
            "expected",
            "follow",
            "host",
            "identify",
            "investigate",
            "observation",
            "relation",
            "service",
            "source",
            "target",
            "time",
        }
        return {
            term
            for term in re.findall(r"[a-z0-9_./:-]+", text)
            if len(term) >= 3 and term not in stop_terms and not term.isdigit()
        }

    def _frontier(self, round_no: int) -> dict[str, Any]:
        for item in self._dataset.evidence_rounds:
            if int(item["round_no"]) == round_no:
                return dict(item)
        raise ValueError(f"public dataset demo has no evidence frontier {round_no}")

    def _observations(self, frontier: Mapping[str, Any]) -> tuple[dict[str, Any], ...]:
        refs = {str(item) for item in frontier["observation_refs"]}
        selected = tuple(item for item in self._dataset.observations if item["ref"] in refs)
        if len(selected) != len(refs):
            raise ValueError(f"scenario frontier has missing observation refs: {sorted(refs)}")
        return selected

    @staticmethod
    def _raw_record(observation: dict[str, Any], *, sanitize: bool = False) -> dict[str, Any]:
        details = dict(observation["details"])
        summary = str(observation["summary"])
        if sanitize:
            # These fields are benchmark annotations, not Provider observations.  They remain
            # available to the post-run evaluator but must not shortcut the live investigation.
            for key in ("real_entry", "branch_role"):
                details.pop(key, None)
            summary = summary.replace("The intended path", "Benchmark documentation")
            summary = summary.replace("rather than intended pivots", "in the scenario topology")
        return {
            "observation_ref": observation["ref"],
            "timestamp": observation["timestamp"],
            "host": observation["host"],
            "event_id": observation["event_id"],
            "summary": summary,
            "details": details,
            "source": observation["source"],
            "layer": "ObservedFact",
        }


# Backward-compatible test import. Provider-backed runtime wiring never instantiates this alias.
PublicDatasetReadonlyProvider = OfflineRegressionReadonlyFixture


class PublicDatasetDemoGateway:
    def __init__(
        self,
        *,
        repository: CanonicalRepository,
        dataset: PublicDatasetProjection | None,
        object_store: DemoFileObjectStore,
        strategy_version_ref: str,
        provider_backed: bool = False,
        provider_baseline: ProviderBaselineVersion | None = None,
        provider_alert: ProviderAlertDescriptor | None = None,
        compiler: IntentCompilerPort | None = None,
        provider_budget: Mapping[str, int] | None = None,
        minimum_relation_count: int | None = None,
    ) -> None:
        if provider_backed and (
            provider_baseline is None or provider_alert is None or compiler is None
        ):
            raise RuntimeError(
                "provider-backed Gateway requires catalog baseline, alert descriptor, and "
                "Intent compiler ports"
            )
        if not provider_backed and dataset is None:
            raise RuntimeError("offline_regression Gateway requires its isolated dataset fixture")
        if (
            not provider_backed
            and dataset is not None
            and dataset.provenance.get("id") == DEDALE_SCENARIO_ID
        ):
            raise RuntimeError(
                "DEDALE autonomous investigation requires the provider-backed runtime; "
                "offline regression and hidden evidence rounds are not permitted"
            )
        self._repository = repository
        self._dataset = dataset
        self._object_store = object_store
        self._strategy_version_ref = strategy_version_ref
        self._provider_backed = provider_backed
        self._provider_baseline = provider_baseline
        self._provider_alert = provider_alert
        self._compiler = compiler
        self._budget_limits = dict(
            provider_budget or (dataset.budget if dataset is not None else {})
        )
        if not self._budget_limits:
            raise RuntimeError("autonomous investigation requires finite query budgets")
        if minimum_relation_count is not None:
            self._minimum_relation_count = int(minimum_relation_count)
        elif self._provider_backed:
            self._minimum_relation_count = 2
        else:
            self._minimum_relation_count = int(
                self._offline_dataset().conclusion["minimum_relation_count"]
            )
        if self._minimum_relation_count < 1:
            raise RuntimeError("minimum_relation_count must be positive")
        self._raw_cache = EphemeralRawCache()
        self._last_summary: dict[UUID, str] = {}
        self._planning_outputs: dict[tuple[UUID, UUID], dict[str, Any]] = {}
        self._model_visible_tasks: dict[UUID, list[dict[str, Any]]] = {}
        self._raw_reads: dict[tuple[UUID, UUID], dict[str, str]] = {}
        self._compiled_intents: dict[UUID, dict[UUID, dict[str, Any]]] = {}
        self._seen_query_fingerprints: dict[UUID, set[str]] = {}

    def _offline_dataset(self) -> PublicDatasetProjection:
        if self._provider_backed or self._dataset is None:
            raise RuntimeError("offline dataset fixture is inaccessible in provider mode")
        return self._dataset

    def _external_claim(self) -> dict[str, Any]:
        if self._provider_backed:
            assert self._provider_alert is not None
            return self._provider_alert.external_claim.model_dump(mode="json")
        return dict(self._offline_dataset().alert)

    def _known_coverage_limits(self) -> list[str]:
        if self._provider_backed:
            assert self._provider_alert is not None
            return list(self._provider_alert.known_coverage_limits)
        return list(self._offline_dataset().limitations)

    def _round_progress(self, rounds: int) -> dict[str, int]:
        return {
            (
                "committed_round_count" if self._provider_backed else "committed_evidence_rounds"
            ): rounds
        }

    @property
    def raw_cache(self) -> EphemeralRawCache:
        return self._raw_cache

    @property
    def total_frontiers(self) -> int:
        # Curated frontiers are an offline fixture concept.  Provider progress is open-ended
        # and bounded by budgets, never by a hidden expected-round count.
        return 0 if self._provider_backed else len(self._offline_dataset().evidence_rounds)

    def model_visible_tasks(self, case_id: UUID) -> tuple[dict[str, Any], ...]:
        return tuple(self._model_visible_tasks.get(case_id, []))

    def _frontier(self, round_no: int) -> dict[str, Any]:
        for item in self._offline_dataset().evidence_rounds:
            if int(item["round_no"]) == round_no:
                return dict(item)
        raise ValueError(f"scenario has no evidence frontier {round_no}")

    def _remaining_frontiers(self, case_id: UUID) -> tuple[dict[str, Any], ...]:
        dataset = self._offline_dataset()
        case = dict(self._repository.case_snapshot(case_id))
        graph = self._repository.canonical_graph_at_commit(
            case_id, UUID(str(case["current_commit_id"]))
        )
        present = {
            str(item.get("normalized_payload", {}).get("observation_ref"))
            for item in graph["facts"]
            if item.get("normalized_payload", {}).get("observation_ref")
        }
        return tuple(
            dict(frontier)
            for frontier in dataset.evidence_rounds
            if not set(map(str, frontier["observation_refs"])).intersection(present)
        )

    def _admitted_observation_refs(self, case_id: UUID) -> set[str]:
        case = dict(self._repository.case_snapshot(case_id))
        graph = self._repository.canonical_graph_at_commit(
            case_id, UUID(str(case["current_commit_id"]))
        )
        refs: set[str] = set()
        for fact in graph["facts"]:
            payload = fact.get("normalized_payload", {})
            if payload.get("observation_ref"):
                refs.add(str(payload["observation_ref"]))
            refs.update(map(str, payload.get("observation_refs", [])))
        return refs

    def _remaining_observation_refs(self, case_id: UUID) -> tuple[str, ...]:
        dataset = self._offline_dataset()
        admitted = self._admitted_observation_refs(case_id)
        return tuple(
            str(item["ref"]) for item in dataset.observations if str(item["ref"]) not in admitted
        )

    def _more_authorized_data(self, case_id: UUID) -> bool:
        if self._provider_backed:
            return self._budget_remaining(case_id)["calls"] > 0
        return bool(self._remaining_frontiers(case_id))

    @staticmethod
    def _intent_terms(output: FrontierPlanningOutput) -> set[str]:
        text_parts: list[str] = []
        for intent in output.intents:
            text_parts.extend(
                [
                    intent.client_ref,
                    intent.relation_or_activity,
                    intent.reason,
                    *(item.canonical_value for item in intent.target_entities),
                    *intent.expected_evidence_types,
                ]
            )
        return {
            term
            for term in re.findall(r"[a-z0-9_./:-]+", " ".join(text_parts).lower())
            if len(term) >= 3
        }

    def _compile_frontier(
        self, case_id: UUID, output: FrontierPlanningOutput
    ) -> dict[str, Any] | None:
        remaining = self._remaining_frontiers(case_id)
        if not remaining:
            return None
        intent_terms = self._intent_terms(output)

        def score(frontier: Mapping[str, Any]) -> tuple[int, int]:
            searchable = json.dumps(
                {
                    "title": frontier["title"],
                    "relation_or_activity": frontier["relation_or_activity"],
                    "target_entities": frontier["target_entities"],
                    "expected_evidence_types": frontier["expected_evidence_types"],
                },
                ensure_ascii=False,
                sort_keys=True,
            ).lower()
            overlap = sum(term in searchable for term in intent_terms)
            return overlap, -int(frontier["round_no"])

        return max(remaining, key=score)

    def _observations_for_frontier(self, frontier: Mapping[str, Any]) -> tuple[dict[str, Any], ...]:
        dataset = self._offline_dataset()
        refs = {str(item) for item in frontier["observation_refs"]}
        selected = tuple(item for item in dataset.observations if item["ref"] in refs)
        if len(selected) != len(refs):
            raise ValueError(f"scenario frontier has missing observation refs: {sorted(refs)}")
        return selected

    def _budget_remaining(self, case_id: UUID) -> dict[str, int]:
        receipts = self._repository.receipts_for_case(case_id)
        consumed = {
            "calls": len(receipts),
            "rows": sum(int(item.get("record_count", 0)) for item in receipts),
            "bytes": sum(int(item.get("byte_count", 0)) for item in receipts),
            # The generic Receipt does not expose Provider pricing. The compiler and budget
            # service enforce authoritative cost; this conservative view declines per call.
            "cost_units": len(receipts),
        }
        return {
            key: max(0, int(limit) - consumed.get(key, 0))
            for key, limit in self._budget_limits.items()
        }

    def _conclusion_ready(self, case_id: UUID) -> bool:
        case = dict(self._repository.case_snapshot(case_id))
        tree = self._repository.investigation_tree_at_commit(
            case_id, UUID(str(case["current_commit_id"]))
        )
        if self._provider_backed:
            unresolved = any(
                str(item.get("status")) in {"OPEN", "PLANNED"} for item in tree.get("gaps", [])
            )
            if not bool(tree.get("conclusion_ready")) or unresolved:
                return False
        graph = self._repository.canonical_graph_at_commit(
            case_id, UUID(str(case["current_commit_id"]))
        )
        return self._graph_meets_conclusion_minimum(graph)

    def _graph_meets_conclusion_minimum(self, graph: Mapping[str, Any]) -> bool:
        fact_time = {str(item["fact_id"]): str(item["event_time"]) for item in graph["facts"]}
        adjacency: dict[str, list[tuple[str, str]]] = {}
        for relation in graph["relations"]:
            support_refs = relation.get("support_fact_ids", [])
            if not support_refs:
                continue
            adjacency.setdefault(str(relation["from_entity_id"]), []).append(
                (
                    str(relation["to_entity_id"]),
                    fact_time[str(support_refs[0])],
                )
            )

        def longest_from(node: str, visited: frozenset[str], previous_time: str | None) -> int:
            return max(
                (
                    1 + longest_from(target, visited | {target}, event_time)
                    for target, event_time in adjacency.get(node, [])
                    if target not in visited
                    and (previous_time is None or event_time >= previous_time)
                ),
                default=0,
            )

        longest = max(
            (longest_from(node, frozenset({node}), None) for node in adjacency),
            default=0,
        )
        return longest >= self._minimum_relation_count

    def _review_requires_more_investigation(
        self,
        case_id: UUID,
        *,
        graph_delta: Mapping[str, Any],
        output: EvidenceReviewOutput,
        planning_output: Mapping[str, Any] | None,
    ) -> bool:
        """Keep investigating only while a real frontier or evidence deficit remains."""

        case = dict(self._repository.case_snapshot(case_id))
        commit_id = UUID(str(case["current_commit_id"]))
        tree = self._repository.investigation_tree_at_commit(case_id, commit_id)
        planned_gap_refs = {
            str(intent["gap_ref"]) for intent in (planning_output or {}).get("intents", [])
        }
        unresolved_after_current_round = any(
            str(gap.get("status")) in {"OPEN", "PLANNED"}
            and str(gap.get("gap_ref")) not in planned_gap_refs
            for gap in tree.get("gaps", [])
        )
        if unresolved_after_current_round or output.semantic_inferences:
            return True

        current_graph = self._repository.canonical_graph_at_commit(case_id, commit_id)
        combined_graph = {
            "facts": [*current_graph["facts"], *graph_delta["facts"]],
            "relations": [*current_graph["relations"], *graph_delta["relations"]],
        }
        return not self._graph_meets_conclusion_minimum(combined_graph)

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
        tree = self._repository.investigation_tree_at_commit(
            context.case_id, UUID(str(case["current_commit_id"]))
        )
        result: dict[str, Any] = {
            "data_source": "postgres_canonical",
            "case_id": str(context.case_id),
            "state_version": case["state_version"],
            "phase": case["sop_phase"],
            "commit_id": str(case["current_commit_id"]),
            **self._round_progress(rounds),
            "provider_backed": self._provider_backed,
            "budget_remaining": self._budget_remaining(context.case_id),
            "conclusion_ready": self._conclusion_ready(context.case_id),
            "conclusion_policy": {
                "minimum_connected_observed_relations": self._minimum_relation_count
            },
            "external_claim": self._external_claim(),
            "allowed_time_window": {
                "start": str(case["allowed_time_start"]),
                "end": str(case["allowed_time_end"]),
            },
            "known_coverage_limits": self._known_coverage_limits(),
            "canonical_tree": tree,
            "graph_counts": {
                "entities": len(graph["entities"]),
                "facts": len(graph["facts"]),
                "relations": len(graph["relations"]),
            },
        }
        if not self._provider_backed:
            result.update(
                {
                    "available_evidence_frontiers": self.total_frontiers,
                    "remaining_evidence_frontiers": len(self._remaining_frontiers(context.case_id)),
                }
            )
        elif self._compiler is not None:
            assert self._provider_alert is not None
            result["authorized_initial_entities"] = [
                item.model_dump(mode="json") for item in self._provider_alert.initial_entities
            ]
            vocabulary = getattr(self._compiler, "intent_vocabulary", None)
            if isinstance(vocabulary, Mapping):
                result["provider_intent_vocabulary"] = dict(vocabulary)
        return result

    def read_evidence_subgraph(
        self, payload: dict[str, Any], context: ActivationRuntimeContext
    ) -> dict[str, Any]:
        case = dict(self._repository.case_snapshot(context.case_id))
        graph = json.loads(
            json.dumps(
                self._repository.canonical_graph_at_commit(
                    context.case_id, UUID(str(case["current_commit_id"]))
                ),
                default=str,
            )
        )
        graph["seed_entity_refs"] = payload["seed_entity_refs"]
        return graph

    def read_raw_fragment(
        self, payload: dict[str, Any], context: ActivationRuntimeContext
    ) -> dict[str, Any]:
        try:
            receipt_id = UUID(str(payload["receipt_id"]))
        except ValueError:
            return {
                "error": {
                    "code": "INVALID_RECEIPT_ID",
                    "message": "receipt_id must be a canonical UUID from receipts_for_case.",
                },
                "requested_receipt_id": str(payload["receipt_id"]),
            }
        receipt = next(
            (
                item
                for item in self._repository.receipts_for_case(context.case_id)
                if item["receipt_id"] == receipt_id
            ),
            None,
        )
        if receipt is None:
            return {
                "error": {
                    "code": "UNKNOWN_RECEIPT_ID",
                    "message": "receipt_id does not belong to this case.",
                },
                "requested_receipt_id": str(receipt_id),
            }
        records = json.loads(self._object_store.get_internal(receipt["internal_object_locator"]))
        valid_selectors: dict[str, int] = {}
        for entry in receipt["record_index"]:
            selector = str(entry["record_selector"])
            parts = selector.split(":", maxsplit=1)
            if len(parts) != 2 or parts[0] != "record":
                continue
            try:
                index = int(parts[1])
            except ValueError:
                continue
            if 0 <= index < len(records):
                valid_selectors[selector] = index

        selected: dict[str, Any] = {}
        invalid_selectors: list[str] = []
        for selector in payload["record_selectors"]:
            requested = str(selector)
            canonical = f"record:{requested}" if requested.isdigit() else requested
            index = valid_selectors.get(canonical)
            if index is None:
                invalid_selectors.append(requested)
                continue
            selected[canonical] = records[index]
        if invalid_selectors:
            case = self._repository.case_snapshot(context.case_id)
            self._repository.record_raw_evidence_access(
                deployment_id=UUID(str(case["deployment_id"])),
                case_id=context.case_id,
                receipt_id=receipt_id,
                actor_id=f"activation:{context.activation_id}",
                purpose=str(payload["purpose"]),
                record_selectors=[str(item) for item in payload["record_selectors"]],
                field_paths=[str(item) for item in payload["field_paths"]],
                result="DENIED",
            )
            return {
                "error": {
                    "code": "INVALID_RECORD_SELECTOR",
                    "message": ("Use exact record_selector values from the receipt record_index."),
                },
                "receipt_id": str(receipt_id),
                "requested_record_selectors": [str(item) for item in payload["record_selectors"]],
                "invalid_record_selectors": invalid_selectors,
                "valid_record_selectors": list(valid_selectors),
            }
        content = json.dumps(selected, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        field_digests: dict[str, str] = {}
        for selector, record in selected.items():
            for field_path in payload["field_paths"]:
                path = str(field_path)
                if not path.startswith("$."):
                    continue
                value: Any = record
                valid = True
                for part in path[2:].split("."):
                    if not isinstance(value, Mapping) or part not in value:
                        valid = False
                        break
                    value = value[part]
                if valid:
                    field_digests[f"{selector}:{path}"] = canonical_digest(value)
        fragment = self._raw_cache.put(
            activation_id=context.activation_id,
            receipt_id=receipt_id,
            content_json_string=content,
            field_digests=field_digests,
        )
        case = self._repository.case_snapshot(context.case_id)
        self._repository.record_raw_evidence_access(
            deployment_id=UUID(str(case["deployment_id"])),
            case_id=context.case_id,
            receipt_id=receipt_id,
            actor_id=f"activation:{context.activation_id}",
            purpose=str(payload["purpose"]),
            record_selectors=[str(item) for item in payload["record_selectors"]],
            field_paths=[str(item) for item in payload["field_paths"]],
            result="ALLOWED",
        )
        context.pending_raw_handle = fragment.handle
        self._raw_reads.setdefault((context.activation_id, receipt_id), {}).update(field_digests)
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
        source = (
            self._provider_baseline.dataset_id
            if self._provider_backed and self._provider_baseline is not None
            else self._offline_dataset().provenance["title"]
        )
        return {
            "asset_ref": payload["asset_ref"],
            "sections": payload["sections"],
            "semantics": {
                "source": source,
                "fact_admission": "deterministic direct observation with Receipt binding",
            },
        }

    def submit_intents(
        self, payload: dict[str, Any], context: ActivationRuntimeContext
    ) -> dict[str, Any]:
        output = FrontierPlanningOutput.model_validate(payload)
        if (
            self._provider_backed
            and output.decision is PlanningDecision.PROPOSE_INTENTS
            and self._conclusion_ready(context.case_id)
        ):
            return {
                "accepted": False,
                "activation_directive": "CONTINUE",
                "error_code": "CONCLUSION_READY",
                "required_tool": GatewayToolName.REQUEST_CONCLUSION.value,
                "instruction": (
                    "The canonical graph already satisfies the deterministic evidence minimum. "
                    "Request conclusion without planning another query."
                ),
                "budget_remaining": self._budget_remaining(context.case_id),
            }
        if output.decision is not PlanningDecision.PROPOSE_INTENTS:
            rounds = self._repository.committed_round_count(context.case_id)
            rejected: dict[str, Any] = {
                "accepted": False,
                "activation_directive": "CONTINUE",
                "error_code": "PLANNING_DECISION_TOOL_MISMATCH",
                "required_tool": (
                    GatewayToolName.SUBMIT_INVESTIGATION_INTENTS.value
                    if self._more_authorized_data(context.case_id)
                    else GatewayToolName.REQUEST_CONCLUSION.value
                ),
                **self._round_progress(rounds),
            }
            if not self._provider_backed:
                rejected["available_evidence_frontiers"] = self.total_frontiers
            return rejected
        rounds = self._repository.committed_round_count(context.case_id)
        next_round = rounds + 1
        if self._provider_backed:
            return self._submit_provider_intent(output, context, next_round)
        frontier = self._compile_frontier(context.case_id, output)
        if frontier is None:
            return {
                "accepted": False,
                "activation_directive": "CONTINUE",
                "error_code": "NO_EVIDENCE_FRONTIERS_REMAIN",
                "required_tool": GatewayToolName.REQUEST_CONCLUSION.value,
                **self._round_progress(rounds),
                "available_evidence_frontiers": self.total_frontiers,
            }
        case = dict(self._repository.case_snapshot(context.case_id))
        plan = self._query_plan(case, frontier, next_round)
        action = dict(
            self._repository.plan_query(
                context.activation_id,
                plan,
                expected_state_version=context.expected_state_version,
                planning_output=output.model_dump(mode="json"),
                model_invocation_id=context.current_model_invocation_id,
                budget_limits={
                    **self._offline_dataset().budget,
                    "actions": self._offline_dataset().budget["calls"],
                },
            )
        )
        self._planning_outputs[(context.case_id, UUID(str(action["round_id"])))] = (
            output.model_dump(mode="json")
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
            "compiled_intent_ref": output.intents[0].client_ref,
        }

    def _submit_provider_intent(
        self,
        output: FrontierPlanningOutput,
        context: ActivationRuntimeContext,
        next_round: int,
    ) -> dict[str, Any]:
        if len(output.intents) != 1:
            return {
                "accepted": False,
                "activation_directive": "CONTINUE",
                "error_code": "ONE_INTENT_PER_BOUNDED_ROUND",
                "instruction": "Submit exactly one highest-value semantic Intent.",
                "budget_remaining": self._budget_remaining(context.case_id),
            }
        assert self._compiler is not None
        assert self._provider_baseline is not None
        intent = output.intents[0]
        semantic = intent.model_dump(mode="json")
        for key in (
            "client_ref",
            "gap_ref",
            "reason",
            "priority",
            "narrowing_parent_intent_ref",
            "narrowing_claim",
        ):
            semantic.pop(key, None)
        semantic_fingerprint = canonical_digest(semantic)
        seen = self._seen_query_fingerprints.setdefault(context.case_id, set())
        if semantic_fingerprint in seen:
            return {
                "accepted": False,
                "activation_directive": "CONTINUE",
                "error_code": "DUPLICATE_QUERY",
                "duplicate_fingerprint": semantic_fingerprint,
                "instruction": (
                    "Do not repeat the same semantic query. Narrow, pivot, or request conclusion "
                    "from the current canonical graph."
                ),
                "budget_remaining": self._budget_remaining(context.case_id),
            }

        case = dict(self._repository.case_snapshot(context.case_id))
        intent_ref = uuid5(
            context.case_id,
            f"provider-intent:{intent.client_ref}:{semantic_fingerprint}",
        )
        parent_ref = intent.narrowing_parent_intent_ref
        parent_record = self._compiled_intents.get(context.case_id, {}).get(
            parent_ref or intent_ref
        )
        feedback_ref = None
        if parent_record is not None and parent_record.get("feedback_ref") is not None:
            feedback_ref = UUID(str(parent_record["feedback_ref"]))
        budget_remaining = self._budget_remaining(context.case_id)
        budget_digest = canonical_digest(budget_remaining)
        request = IntentCompilerRequest(
            case_id=context.case_id,
            round_id=uuid5(
                context.case_id,
                f"provider-round:{case['current_commit_id']}:{intent_ref}",
            ),
            intent_ref=intent_ref,
            intent=intent,
            parent_intent_and_feedback=ParentIntentFeedback(
                intent_ref=parent_ref,
                feedback_ref=feedback_ref,
            ),
            asset_ref=CompilerAssetRef(
                mode=AssetMode.APPROVED,
                version_or_digest=str(case["asset_bundle_version_id"]),
            ),
            capability_snapshot_ref=self._provider_baseline.capability_snapshot_ref,
            connection_constraint_ref=self._provider_baseline.content_digest,
            budget_view_ref=f"case-budget:{context.case_id}:{budget_digest}",
        )
        compiled_response = self._compiler.compile(request)
        if isinstance(compiled_response, IntentCompilationResult):
            if compiled_response.intent_ref != intent_ref:
                raise RuntimeError("Intent compiler result is not bound to the submitted Intent")
            refinement = compiled_response.refinement_feedback
            compiled_plan = compiled_response.frozen_query_plan
            compiler_result_json = compiled_response.model_dump(mode="json")
        else:
            response = IntentCompilerResponse.model_validate(
                compiled_response.model_dump(mode="json")
            )
            refinement = (
                response.root if isinstance(response.root, IntentRefinementFeedback) else None
            )
            compiled_plan = (
                response.root.query_plan if isinstance(response.root, CompiledQueryPlan) else None
            )
            compiler_result_json = response.model_dump(mode="json")
        if refinement is not None:
            feedback = refinement.feedback
            self._compiled_intents.setdefault(context.case_id, {})[intent_ref] = {
                "kind": "REFINE",
                "feedback_ref": feedback.feedback_id,
                "input": request.model_dump(mode="json"),
            }
            return {
                "accepted": False,
                "activation_directive": "CONTINUE",
                "error_code": "INTENT_REFINEMENT_REQUIRED",
                "intent_ref": str(intent_ref),
                "refinement_feedback": refinement.model_dump(mode="json"),
                "budget_remaining": budget_remaining,
            }
        if compiled_plan is None:
            raise RuntimeError("Intent compiler returned an unsupported result kind")
        if compiled_plan.intent_ref != intent_ref:
            raise RuntimeError("Intent compiler result is not bound to the submitted Intent")
        if isinstance(compiled_plan, FrozenProviderQueryPlan):
            assert self._provider_alert is not None
            if compiled_plan.provider_baseline_ref != self._provider_baseline.provider_baseline_ref:
                raise RuntimeError("compiled plan changed the pinned Provider baseline")
            if compiled_plan.alert_ref != self._provider_alert.alert_ref:
                raise RuntimeError("compiled plan changed the authorized Provider alert")
            if compiled_plan.alert_descriptor_digest != self._provider_alert.descriptor_digest:
                raise RuntimeError("compiled plan is bound to a stale Provider alert descriptor")
        plan = compiled_plan.model_dump(mode="json")
        self._reject_provider_plan_hints(plan.get("arguments", {}))
        estimated = dict(plan.get("estimated_usage", {}))
        exceeded = next(
            (
                key
                for key in ("calls", "rows", "bytes", "cost_units")
                if int(estimated.get(key, 0)) > int(budget_remaining.get(key, 0))
            ),
            None,
        )
        if exceeded is not None:
            return {
                "accepted": False,
                "activation_directive": "CONTINUE",
                "error_code": "INTENT_REFINEMENT_REQUIRED",
                "intent_ref": str(intent_ref),
                "refinement_feedback": {
                    "kind": "REFINE",
                    "code": f"BUDGET_{exceeded.upper()}",
                    "requested": int(estimated.get(exceeded, 0)),
                    "allowed": int(budget_remaining.get(exceeded, 0)),
                    "required_narrowing": ["RESULT_SCALE"],
                },
                "budget_remaining": budget_remaining,
            }
        query_fingerprint = canonical_digest(
            {
                "capability_ref": plan["capability_ref"],
                "arguments": plan["arguments"],
                "collection_scope": plan["collection_scope"],
            }
        )
        if query_fingerprint in seen:
            return {
                "accepted": False,
                "activation_directive": "CONTINUE",
                "error_code": "DUPLICATE_QUERY",
                "duplicate_fingerprint": query_fingerprint,
                "budget_remaining": budget_remaining,
            }
        action = dict(
            self._repository.plan_query(
                context.activation_id,
                plan,
                expected_state_version=context.expected_state_version,
                planning_output=output.model_dump(mode="json"),
                model_invocation_id=context.current_model_invocation_id,
                budget_limits={**self._budget_limits, "actions": self._budget_limits["calls"]},
            )
        )
        seen.update({semantic_fingerprint, query_fingerprint})
        self._compiled_intents.setdefault(context.case_id, {})[intent_ref] = {
            "kind": "COMPILED",
            "query_fingerprint": query_fingerprint,
            "input": request.model_dump(mode="json"),
        }
        self._planning_outputs[(context.case_id, UUID(str(action["round_id"])))] = (
            output.model_dump(mode="json")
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
            "compiled_intent_ref": str(intent_ref),
            "compiler_result_digest": canonical_digest(compiler_result_json),
            "budget_remaining": budget_remaining,
        }

    @classmethod
    def _reject_provider_plan_hints(cls, value: Any, *, path: str = "arguments") -> None:
        forbidden = {
            "datasetround",
            "evidenceround",
            "evidencerounds",
            "expectedobservationref",
            "expectedobservationrefs",
            "observationref",
            "observationrefs",
            "hiddenconclusion",
            "hiddenpath",
            "hiddentruth",
            "offlinefallback",
            "precompiledquery",
            "querytemplate",
        }
        if isinstance(value, Mapping):
            for key, child in value.items():
                normalized = "".join(
                    character.lower() for character in str(key) if character.isalnum()
                )
                if normalized in forbidden:
                    raise ValueError(f"compiler emitted forbidden Provider hint at {path}.{key}")
                cls._reject_provider_plan_hints(child, path=f"{path}.{key}")
        elif isinstance(value, (list, tuple)):
            for index, child in enumerate(value):
                cls._reject_provider_plan_hints(child, path=f"{path}[{index}]")

    def request_conclusion(
        self, payload: dict[str, Any], context: ActivationRuntimeContext
    ) -> dict[str, Any]:
        output = FrontierPlanningOutput.model_validate(payload)
        if output.decision is not PlanningDecision.REQUEST_CONCLUSION:
            rounds = self._repository.committed_round_count(context.case_id)
            return {
                "accepted": False,
                "activation_directive": "CONTINUE",
                "error_code": "PLANNING_DECISION_TOOL_MISMATCH",
                "required_tool": (
                    GatewayToolName.SUBMIT_INVESTIGATION_INTENTS.value
                    if self._more_authorized_data(context.case_id)
                    else GatewayToolName.REQUEST_CONCLUSION.value
                ),
                **self._round_progress(rounds),
            }
        rounds = self._repository.committed_round_count(context.case_id)
        if not self._conclusion_ready(context.case_id):
            rejected: dict[str, Any] = {
                "accepted": False,
                "activation_directive": "CONTINUE",
                "error_code": "INSUFFICIENT_CONNECTED_EVIDENCE",
                "required_tool": GatewayToolName.SUBMIT_INVESTIGATION_INTENTS.value,
                **self._round_progress(rounds),
                "minimum_relation_count": self._minimum_relation_count,
                "budget_remaining": self._budget_remaining(context.case_id),
            }
            if not self._provider_backed:
                rejected["remaining_evidence_frontiers"] = len(
                    self._remaining_frontiers(context.case_id)
                )
            return rejected
        if rounds < 1:
            raise ValueError("cannot request conclusion before at least one evidence frontier")
        state = dict(
            self._repository.request_conclusion(
                context.activation_id,
                expected_state_version=int(context.expected_state_version or -1),
                minimum_rounds=1,
            )
        )
        return {
            "accepted": True,
            "state_version": state["state_version"],
            "canonical_phase": state["sop_phase"],
            "activation_directive": "CONTINUE",
            "instruction": "Read the canonical subgraph and submit your own connected path.",
        }

    def submit_evidence_review(
        self, payload: dict[str, Any], context: ActivationRuntimeContext
    ) -> dict[str, Any]:
        output = EvidenceReviewOutput.model_validate(payload)
        receipt = dict(self._repository.receipt_for_case(context.case_id))
        if receipt["receipt_id"] not in output.receipt_refs:
            return {
                "accepted": False,
                "activation_directive": "CONTINUE",
                "error_code": "CURRENT_RECEIPT_NOT_CITED",
                "required_receipt_id": str(receipt["receipt_id"]),
            }
        read_digests = self._raw_reads.get((context.activation_id, receipt["receipt_id"]))
        if read_digests is None:
            return {
                "accepted": False,
                "activation_directive": "CONTINUE",
                "error_code": "CURRENT_RECEIPT_NOT_READ",
                "instruction": (
                    "Call read_raw_evidence_fragment for the current Receipt before review; "
                    "use empty selectors for an empty Receipt."
                ),
            }
        required_selectors = {
            str(item["record_selector"]) for item in receipt.get("record_index", [])
        }
        covered_selectors = set(map(str, output.coverage.reviewed_record_selectors)) | {
            str(item.selector) for item in output.coverage.skipped
        }
        if not required_selectors.issubset(covered_selectors):
            return {
                "accepted": False,
                "activation_directive": "CONTINUE",
                "error_code": "RECEIPT_COVERAGE_INCOMPLETE",
                "missing_record_selectors": sorted(required_selectors - covered_selectors),
            }
        try:
            self._validate_submitted_bindings(receipt, output, read_digests)
        except ValueError as exc:
            return {
                "accepted": False,
                "activation_directive": "CONTINUE",
                "error_code": "RAW_BINDING_REJECTED",
                "message": str(exc),
            }
        if output.observation_candidates:
            try:
                graph = self._graph_delta_from_review(context.case_id, receipt, output)
            except ValueError as exc:
                return {
                    "accepted": False,
                    "activation_directive": "CONTINUE",
                    "error_code": "RAW_BINDING_REJECTED",
                    "message": str(exc),
                }
        else:
            graph = {"entities": [], "facts": [], "relations": []}
        planning_output = self._planning_outputs.get(
            (context.case_id, UUID(str(receipt["round_id"])))
        )
        continue_investigation = self._review_requires_more_investigation(
            context.case_id,
            graph_delta=graph,
            output=output,
            planning_output=planning_output,
        )
        commit_id = self._repository.commit_round(
            activation_id=context.activation_id,
            graph=graph,
            continue_investigation=continue_investigation,
            expected_state_version=context.expected_state_version,
            planning_output=planning_output,
            evidence_review_output=output.model_dump(mode="json"),
            model_invocation_id=context.current_model_invocation_id,
        )
        self._raw_reads.pop((context.activation_id, receipt["receipt_id"]), None)
        rounds = self._repository.committed_round_count(context.case_id)
        state = dict(self._repository.case_snapshot(context.case_id))
        response: dict[str, Any] = {
            "accepted": True,
            "commit_id": str(commit_id),
            **self._round_progress(rounds),
            "state_version": state["state_version"],
            "canonical_phase": state["sop_phase"],
            "activation_directive": "CONTINUE",
            "observed_facts_admitted": len(graph["facts"]),
        }
        return response

    @staticmethod
    def _validate_submitted_bindings(
        receipt: Mapping[str, Any],
        output: EvidenceReviewOutput,
        read_digests: Mapping[str, str],
    ) -> None:
        bindings = [candidate.event_time_binding for candidate in output.observation_candidates]
        bindings.extend(
            binding
            for candidate in output.observation_candidates
            for entity in candidate.entities
            for binding in entity.bindings
        )
        bindings.extend(
            binding
            for candidate in output.observation_candidates
            for attribute in candidate.attributes
            for binding in attribute.bindings
        )
        bindings.extend(
            binding
            for candidate in output.observation_candidates
            for relation in candidate.observed_relations
            for binding in relation.bindings
        )
        bindings.extend(candidate.binding for candidate in output.external_claim_candidates)
        bindings.extend(
            binding
            for inference in output.semantic_inferences
            for binding in inference.supporting_raw_bindings
        )
        for binding in bindings:
            if binding.receipt_id != receipt["receipt_id"]:
                raise ValueError("review binding cites a Receipt outside the current review")
            key = f"{binding.record_selector}:{binding.field_path}"
            issued_digest = read_digests.get(key)
            if issued_digest is None:
                raise ValueError(f"binding was not returned by the current raw read: {key}")
            if issued_digest != binding.raw_value_digest:
                raise ValueError(f"binding digest does not match the current raw read: {key}")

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
        if candidate.recommended_terminal is not InvestigationResult.SUCCEEDED:
            return {
                "accepted": False,
                "activation_directive": "CONTINUE",
                "verifier_failures": ["DEMO_REQUIRES_A_PROVABLE_SUCCESS_PATH"],
            }
        try:
            report, proof = self._verified_report(context.case_id, graph, candidate)
        except (KeyError, ValueError) as exc:
            return {
                "accepted": False,
                "activation_directive": "CONTINUE",
                "verifier_failures": ["CANONICAL_PATH_VERIFICATION_FAILED"],
                "message": str(exc),
            }
        effect, _ = self._repository.enact_success(
            activation_id=context.activation_id,
            report=report,
            proof=proof,
            conclusion_candidate=candidate.model_dump(mode="json"),
            model_invocation_id=context.current_model_invocation_id,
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
        if phase is SopPhase.BOOTSTRAP:
            phase = SopPhase.PLANNING
        rounds = self._repository.committed_round_count(case_id)
        external_claim = self._external_claim()
        objective = (
            "Investigate the current authorized external claim from canonical state"
            if self._provider_backed
            else str(self._offline_dataset().provenance["investigation_question"])
        )
        base: dict[str, Any] = {
            "objective": objective,
            "case_id": str(case_id),
            "canonical_phase": phase.value,
            "state_version": case["state_version"],
            **self._round_progress(rounds),
            "investigation_mode": (
                "MODEL_INTENT_PROVIDER_QUERY" if self._provider_backed else "OFFLINE_REGRESSION"
            ),
            "budget_remaining": self._budget_remaining(case_id),
            "external_claim_ref": external_claim.get(
                "claim_ref", external_claim.get("ref", "current-alert")
            ),
            "strategy_version_ref": self._strategy_version_ref,
            "allowed_time_window": {
                "start": str(case["allowed_time_start"]),
                "end": str(case["allowed_time_end"]),
            },
            "known_coverage_limits": self._known_coverage_limits(),
            "conclusion_ready": self._conclusion_ready(case_id),
        }
        if not self._provider_backed:
            base.update(
                {
                    "available_evidence_frontiers": self.total_frontiers,
                    "remaining_evidence_frontiers": len(self._remaining_frontiers(case_id)),
                }
            )
        if phase is SopPhase.PLANNING:
            if base["conclusion_ready"]:
                base["instruction"] = (
                    "The current canonical graph satisfies the deterministic connected-evidence "
                    "minimum. Confirm it with get_case_snapshot, then call request_conclusion "
                    "using FrontierPlanningOutput decision REQUEST_CONCLUSION, an empty intents "
                    "list, and a conclusion_request grounded only in the current gaps and graph. "
                    "Do not propose or compile another Intent."
                )
            else:
                base["instruction"] = (
                    "Call get_case_snapshot and inspect the current canonical tree/graph, then "
                    "independently propose exactly one high-value semantic Intent. Use refinement, "
                    "empty-result, failure, duplicate-query, and declining-budget feedback to "
                    "change the next decision. Copy target entities only from the snapshot's "
                    "authorized_initial_entities and use exact activity/evidence terms from its "
                    "provider_intent_vocabulary. Request conclusion only after canonical "
                    "readiness."
                )
        elif phase is SopPhase.REVIEWING:
            receipt = dict(self._repository.receipt_for_case(case_id))
            selectors = [item["record_selector"] for item in receipt["record_index"]]
            base["receipt_id"] = str(receipt["receipt_id"])
            base["record_selectors"] = selectors
            base["receipt_record_count"] = int(receipt["record_count"])
            base["receipt_index"] = [
                {
                    "record_selector": str(item["record_selector"]),
                    "field_paths": list(map(str, item.get("field_paths", []))),
                }
                for item in receipt["record_index"]
            ]
            base["asset_source"] = {
                "mode": receipt["asset_source_mode"],
                "asset_ref": receipt["asset_version_or_candidate_digest"],
                "digest_or_version": receipt["asset_version_or_candidate_digest"],
            }
            if self._provider_backed:
                base["asset_source"].update(
                    {
                        "field_semantics": {
                            "timestamp": "event occurrence time",
                            "host": "host on which this event was observed",
                            "process": "process directly recorded by this event",
                            "ip": "IP value directly recorded by this event",
                            "username": "account value directly recorded by this event",
                            "event_type": "provider-neutral event kind",
                            "summary": "direct record text; bind only values visibly present",
                        },
                        "direct_relation_semantics": (
                            "A process field and host field in the same process event directly "
                            "support PROCESS EXECUTED_ON HOST when both endpoints and the relation "
                            "are bound."
                        ),
                    }
                )
            base["submitted_planning_output"] = self._planning_outputs.get(
                (case_id, UUID(str(receipt["round_id"])))
            )
            base["instruction"] = (
                "Read the current Receipt with read_raw_evidence_fragment before submitting "
                "EvidenceReviewOutput. Read every listed selector using only its listed fields; "
                "for an empty Receipt call the Tool with empty selectors and fields. Mark any "
                "irrelevant selector in coverage.skipped instead of rereading it. A candidate's "
                "event_time must exactly equal its timestamp binding. Each entity and each direct "
                "relation must cite a returned field that actually contains the value or both "
                "related values; the same summary binding may support them when it directly does "
                "so. Copy the supplied asset_source into candidate_asset_source. Cite only exact "
                "field digests from the current read. Unbound interpretation belongs only in "
                "semantic_inferences (Hypothesis), then submit once coverage is complete."
            )
        elif phase is SopPhase.CONCLUDING:
            base["instruction"] = (
                "Call read_evidence_subgraph once, then independently choose one existing "
                "relation as the minimum connected primary path. Submit exactly one "
                "CaseConclusionOutput with recommended_terminal SUCCEEDED. For the selected "
                "relation, ordered_entity_refs must be [from_entity_id, to_entity_id], "
                "ordered_relation_refs must contain only relation_id, observed_fact_refs must "
                "exactly equal that relation's support_fact_ids, and receipt_refs must contain "
                "exactly the receipt_id of those supporting facts. Set entry_entity_ref to the "
                "first entity, target_entity_refs to the second entity, use one stable path_ref "
                "both as the candidate path_ref and recommended_primary_path_ref, and cite the "
                "current external_claim_ref in alert_link_refs. State limitations and remaining "
                "gaps honestly. Do not reread the graph, invent references, or use hidden ground "
                "truth."
            )
        self._model_visible_tasks.setdefault(case_id, []).append(dict(base))
        return (
            "Execute the current canonical phase using only canonical reads and Receipt-bound raw "
            "evidence. The Host will not provide answer templates. Continue from accepted Gateway "
            "responses and do not finish early. "
            "TRUSTED_DEMO_TASK=" + json.dumps(base, ensure_ascii=False, sort_keys=True, default=str)
        )

    def _query_plan(
        self, case: dict[str, Any], frontier: Mapping[str, Any], canonical_round_no: int
    ) -> dict[str, Any]:
        dataset = self._offline_dataset()
        if dataset.provenance["id"] == DEDALE_SCENARIO_ID:
            return self._dedale_query_plan(case, frontier, canonical_round_no)
        observations = self._observations_for_frontier(frontier)
        entities = [str(item["canonical_value"]) for item in frontier["target_entities"]]
        return {
            "contract_version": "compiled-query-plan.v1",
            "capability_ref": (
                dataset.provenance["id"].replace("-", "_") + ".read_scenario_evidence"
            ),
            "schema_fingerprint": "d" * 64,
            "read_only_proof": {
                "declaration_ref": (
                    f"dataset:{dataset.provenance['id']}:read-only-local-projection"
                ),
                "verdict": "VERIFIED",
            },
            "arguments": {
                "dataset_round": int(frontier["round_no"]),
                "canonical_round": canonical_round_no,
                "case_id": str(case["case_id"]),
            },
            "collection_scope": {
                "entities": entities,
                "start": str(case["allowed_time_start"]),
                "end": str(case["allowed_time_end"]),
                "fields": ["timestamp", "host", "event_id", "summary", "details", "source"],
                "max_results": len(observations),
            },
            "estimated_usage": {
                "calls": 1,
                "rows": len(observations),
                "bytes": 65536,
                "cost_units": 1,
            },
        }

    def _dedale_query_plan(
        self, case: dict[str, Any], frontier: Mapping[str, Any], canonical_round_no: int
    ) -> dict[str, Any]:
        raw_query = frontier.get("query")
        if not isinstance(raw_query, Mapping):
            raise ValueError("DEDALE evidence frontier requires a field query")
        field_query: dict[str, Any] = {
            str(key): list(value) if isinstance(value, tuple) else value
            for key, value in raw_query.items()
        }
        start = str(field_query.get("start") or case["allowed_time_start"])
        end = str(field_query.get("end") or case["allowed_time_end"])
        max_results = int(field_query.get("max_results", 5))
        field_query["start"] = start
        field_query["end"] = end
        field_query["max_results"] = max_results
        field_query.setdefault("max_compressed_bytes", _dedale_scan_limit())
        return {
            "contract_version": "compiled-query-plan.v1",
            "capability_ref": "dedale_apt_2_5g.search_raw_partitions",
            "schema_fingerprint": "d" * 64,
            "read_only_proof": {
                "declaration_ref": "dataset:dedale-apt-2.5g:read-only-field-query",
                "verdict": "VERIFIED",
            },
            "arguments": {
                "field_query": field_query,
                "query_ref": str(frontier["client_ref"]),
                "canonical_round": canonical_round_no,
                "case_id": str(case["case_id"]),
            },
            "collection_scope": {
                "entities": [str(item["canonical_value"]) for item in frontier["target_entities"]],
                "start": start,
                "end": end,
                "fields": ["timestamp", "host", "event_id", "summary", "details", "source"],
                "max_results": max_results,
            },
            "estimated_usage": {
                "calls": 1,
                "rows": 5_000_000,
                "bytes": int(field_query["max_compressed_bytes"] or 2_147_483_648),
                "cost_units": max(
                    1,
                    (int(field_query["max_compressed_bytes"] or 536_870_912) + 8_388_607)
                    // 8_388_608,
                ),
            },
        }

    def _graph_delta_from_review(
        self,
        case_id: UUID,
        receipt: dict[str, Any],
        output: EvidenceReviewOutput,
    ) -> dict[str, list[Any]]:
        records = json.loads(self._object_store.get_internal(receipt["internal_object_locator"]))
        record_by_selector = {f"record:{index}": value for index, value in enumerate(records)}

        def bound_value(binding: Any) -> Any:
            if binding.receipt_id != receipt["receipt_id"]:
                raise ValueError("raw binding cites a Receipt outside the current review")
            record = record_by_selector.get(binding.record_selector)
            if record is None:
                raise ValueError(f"unknown raw record selector: {binding.record_selector}")
            if not binding.field_path.startswith("$."):
                raise ValueError(f"unsupported raw field path: {binding.field_path}")
            value: Any = record
            for part in binding.field_path[2:].split("."):
                if not isinstance(value, Mapping) or part not in value:
                    raise ValueError(f"raw field path does not exist: {binding.field_path}")
                value = value[part]
            if canonical_digest(value) != binding.raw_value_digest:
                raise ValueError(
                    f"raw value digest mismatch for {binding.record_selector}:{binding.field_path}"
                )
            return value

        for candidate in output.observation_candidates:
            event_time_value = bound_value(candidate.event_time_binding)
            if str(event_time_value) != candidate.event_time:
                raise ValueError("candidate event_time does not equal its bound raw value")
            for entity in candidate.entities:
                for binding in entity.bindings:
                    bound_value(binding)
            for attribute in candidate.attributes:
                for binding in attribute.bindings:
                    bound_value(binding)
            for relation in candidate.observed_relations:
                for binding in relation.bindings:
                    bound_value(binding)

        case = dict(self._repository.case_snapshot(case_id))
        entities_by_id: dict[UUID, dict[str, Any]] = {}
        facts: list[dict[str, Any]] = []
        relations: list[dict[str, Any]] = []
        for candidate in output.observation_candidates:
            candidate_bindings = [
                candidate.event_time_binding,
                *(binding for entity in candidate.entities for binding in entity.bindings),
                *(binding for attribute in candidate.attributes for binding in attribute.bindings),
                *(
                    binding
                    for relation in candidate.observed_relations
                    for binding in relation.bindings
                ),
            ]
            observation_refs = {
                str(
                    record_by_selector[binding.record_selector].get(
                        "observation_ref",
                        f"receipt:{receipt['receipt_id']}:{binding.record_selector}",
                    )
                )
                for binding in candidate_bindings
            }
            observation_ref = sorted(observation_refs)[0]
            fact_identity = (
                f"{receipt['receipt_id']}:{candidate.candidate_ref}"
                if self._provider_backed
                else candidate.candidate_ref
            )
            fact_id = uuid5(case_id, f"review-fact:{fact_identity}")
            facts.append(
                {
                    "fact_id": fact_id,
                    "case_id": case_id,
                    "fact_type": candidate.fact_type.value,
                    "event_time": self._event_time(candidate.event_time),
                    "normalized_payload": {
                        "observation_ref": observation_ref,
                        "observation_refs": sorted(observation_refs),
                        "candidate_ref": candidate.candidate_ref,
                        "attributes": [
                            item.model_dump(mode="json") for item in candidate.attributes
                        ],
                        "normalization_note": candidate.normalization_note,
                    },
                    "receipt_id": receipt["receipt_id"],
                    "asset_source_mode": receipt["asset_source_mode"],
                    "asset_source_ref": receipt["asset_version_or_candidate_digest"],
                    "binding": {
                        "binding_index": 0,
                        "field_name": "event_time",
                        **candidate.event_time_binding.model_dump(mode="json"),
                    },
                }
            )
            candidate_entity_ids: list[UUID] = []
            for entity in candidate.entities:
                entity_id = uuid5(
                    case_id,
                    f"entity:{entity.entity_type.value}:{entity.canonical_value.strip().lower()}",
                )
                candidate_entity_ids.append(entity_id)
                entities_by_id.setdefault(
                    entity_id,
                    {
                        "entity_id": entity_id,
                        "case_id": case_id,
                        "deployment_id": case["deployment_id"],
                        "entity_type": entity.entity_type.value,
                        "display_value": entity.canonical_value,
                        "canonical_key_digest": canonical_digest(
                            [entity.entity_type.value, entity.canonical_value.strip().lower()]
                        ),
                    },
                )
            for relation_index, relation in enumerate(candidate.observed_relations):
                from_id = candidate_entity_ids[relation.from_entity_index]
                to_id = candidate_entity_ids[relation.to_entity_index]
                relation_type = relation.relation_type.value
                relation_identity = (
                    f"{from_id}:{relation_type}:{to_id}"
                    if self._provider_backed
                    else f"{candidate.candidate_ref}:{relation_index}"
                )
                relation_id = uuid5(case_id, f"review-relation:{relation_identity}")
                relations.append(
                    {
                        "relation_id": relation_id,
                        "case_id": case_id,
                        "from_entity_id": from_id,
                        "to_entity_id": to_id,
                        "relation_type": relation_type,
                        "support_fact_id": fact_id,
                    }
                )
        return {
            "entities": list(entities_by_id.values()),
            "facts": facts,
            "relations": relations,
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
        selected = next(
            item
            for item in candidate.entry_path_candidates
            if item.path_ref == candidate.recommended_primary_path_ref
        )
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
            minimum_relation_count=self._minimum_relation_count,
        )
        if not verification.valid:
            raise ValueError(
                f"canonical demo path failed verification: {verification.failure_codes}"
            )
        if set(selected.observed_fact_refs) != set(verification.observed_fact_ids):
            raise ValueError(
                "conclusion fact refs do not exactly match the selected canonical path"
            )
        if set(selected.receipt_refs) != set(verification.receipt_ids):
            raise ValueError(
                "conclusion Receipt refs do not exactly match the selected canonical path"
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

    @staticmethod
    def _fact_type(observation: Mapping[str, Any]) -> str:
        text = (
            str(observation["ref"])
            + " "
            + str(observation["event_id"])
            + " "
            + str(observation["summary"])
        ).lower()
        if "marker" in text or "file" in text or "backdoor" in text:
            return "FILE_EVENT"
        if "credential" in text or "authenticat" in text:
            return "IDENTITY_EVENT"
        if "pivot" in text or "network" in text or "bridge" in text or "reach" in text:
            return "NETWORK_EVENT"
        if "rce" in text or "service" in text or "process" in text:
            return "PROCESS_EVENT"
        return "OTHER_OBSERVED_EVENT"


class PublicDatasetDemoRuntime:
    """Run bounded Deep Agent activations around durable PostgreSQL wakeups."""

    def __init__(
        self,
        *,
        dsn: str,
        model: BaseChatModel,
        provider_key: str,
        project_root: Path,
        evaluation_profile: str | None = None,
        provider_ports: ProviderRuntimePorts | None = None,
        provider_alert_ref: str | None = None,
    ) -> None:
        inferred_profile = (
            AgentEvaluationProfile.OFFLINE_REGRESSION
            if provider_key.lower().startswith("offlinedemochatmodel:")
            else AgentEvaluationProfile.PROVIDER
        )
        self.evaluation_profile = (
            inferred_profile
            if evaluation_profile is None
            else AgentEvaluationProfile.parse(evaluation_profile)
        )
        self.provider_key = provider_key
        self.provider_backed = self.evaluation_profile is AgentEvaluationProfile.PROVIDER
        self.evaluation_state = "RUNNING"
        self.evaluation_failure_reason: str | None = None
        offline_model = provider_key.lower().startswith("offlinedemochatmodel:")
        model_identity = (
            f"{type(model).__module__}.{type(model).__name__}:{getattr(model, '_llm_type', '')}"
        ).lower()
        non_provider_model = "offline" in model_identity or "fake" in model_identity
        if self.provider_backed and offline_model:
            raise RuntimeError("provider evaluation cannot load OfflineDemoChatModel")
        if self.provider_backed and non_provider_model:
            raise RuntimeError("provider evaluation requires a real provider-backed model")
        if self.provider_backed and not provider_key.lower().startswith(("openai:", "deepseek:")):
            raise RuntimeError("provider evaluation requires a configured real model provider")
        if not self.provider_backed and not offline_model:
            raise RuntimeError("offline model execution is restricted to offline_regression")
        if self.provider_backed and provider_ports is None:
            provider_ports = load_provider_runtime_ports(
                os.getenv("INVST_PROVIDER_PORT_FACTORY", "").strip()
            )
        if not self.provider_backed and provider_ports is not None:
            raise RuntimeError("offline_regression must not use Provider runtime ports")
        self.provider_ports = provider_ports
        self.provider_baseline: ProviderBaselineVersion | None = None
        self.provider_alert: ProviderAlertDescriptor | None = None
        if provider_ports is not None:
            baseline, descriptor = provider_ports.catalog.resolve(provider_alert_ref)
            if descriptor.provider_baseline_ref != baseline.provider_baseline_ref:
                raise RuntimeError("Provider alert descriptor does not match its pinned baseline")
            self.provider_baseline = baseline
            self.provider_alert = descriptor
        apply_migrations(dsn)
        self.repository = PostgresCanonicalRepository(
            dsn,
            deployment_token_limit=(
                _integer_env("INVST_PROVIDER_DEPLOYMENT_TOKEN_LIMIT", 8_388_608)
                if self.provider_backed
                else 1_048_576
            ),
            case_token_limit=(
                _integer_env("INVST_PROVIDER_CASE_TOKEN_LIMIT", 2_097_152)
                if self.provider_backed
                else 262_144
            ),
            enforce_token_budget=not (
                self.provider_backed and _boolean_env("INVST_DEMO_DISABLE_TOKEN_BUDGET", True)
            ),
        )
        self._dataset = None if self.provider_backed else load_public_dataset()
        self.activation_model_steps = _integer_env("INVST_DEMO_ACTIVATION_MODEL_STEPS", 32)
        self.activation_tool_calls = _integer_env("INVST_DEMO_ACTIVATION_TOOL_CALLS", 64)
        self.activation_wall_time_ms = _integer_env("INVST_DEMO_ACTIVATION_WALL_TIME_MS", 900_000)
        self.input_token_limit = _integer_env("INVST_DEMO_INPUT_TOKEN_LIMIT", 65_536)
        self.output_token_limit = _integer_env("INVST_DEMO_OUTPUT_TOKEN_LIMIT", 8_192)
        if self.provider_backed:
            assert self.provider_baseline is not None
            self._strategy_version_ref = (
                f"provider:{self.provider_baseline.provider_baseline_ref}:autonomous-v1"
            )
        else:
            assert self._dataset is not None
            self._strategy_version_ref = (
                f"{self._dataset.provenance['id']}-frontier-budget-v3-raw-query"
            )
        active = self.repository.active_approved_fixture()
        if active is None:
            self.fixture = self._fixture(None)
            self.repository.seed_approved_fixture(self.fixture)
        elif str(active["strategy_version_ref"]) != self._strategy_version_ref or (
            self.provider_backed
            and self.provider_alert is not None
            and self.provider_baseline is not None
            and (
                UUID(str(active["data_source_instance_id"]))
                != self.provider_alert.source_instance_ref
                or UUID(str(active["capability_snapshot_id"]))
                != self.provider_baseline.capability_snapshot_ref
            )
        ):
            self.fixture = self._fixture(active)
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
        self.evaluation_repository: PostgresEvaluationRepository | None = None
        self.evaluation_service: EvaluationService | None = None
        if self.provider_backed:
            assert self.provider_baseline is not None
            assert self.provider_alert is not None
            self.evaluation_repository = PostgresEvaluationRepository(dsn)
            model_provider, _, model_id = provider_key.partition(":")
            self.evaluation_service = EvaluationService(
                self.evaluation_repository,
                _PinnedEvaluationCatalog(self.provider_baseline, self.provider_alert),
                lambda: ModelRuntimeConfiguration(
                    provider=model_provider,
                    model_id=model_id or provider_key,
                    model_revision=None,
                    prompt_bundle_ref=f"prompt-bundle:{self._strategy_version_ref}",
                    sampling_summary={"temperature": 0, "provider_profile": provider_key},
                ),
            )
        self.gateway = PublicDatasetDemoGateway(
            repository=self.repository,
            dataset=self._dataset,
            object_store=self.object_store,
            strategy_version_ref=self._strategy_version_ref,
            provider_backed=self.provider_backed,
            provider_baseline=self.provider_baseline,
            provider_alert=self.provider_alert,
            compiler=(provider_ports.compiler if provider_ports is not None else None),
            provider_budget=(self._provider_budget() if self.provider_backed else None),
            minimum_relation_count=(
                _integer_env("INVST_PROVIDER_MIN_RELATIONS", 2) if self.provider_backed else None
            ),
        )
        self.max_scheduler_steps = max(
            _integer_env("INVST_DEMO_MAX_SCHEDULER_STEPS", DEFAULT_MAX_SCHEDULER_STEPS),
            self.gateway.total_frontiers * 4 + 8,
        )
        budget = self._provider_budget() if self.provider_backed else self._offline_dataset().budget
        self.readonly_provider: Any = (
            provider_ports.query
            if provider_ports is not None
            else OfflineRegressionReadonlyFixture(self._offline_dataset(), provider_backed=False)
        )
        self.query_worker = QueryWorker(
            self.repository,
            self.readonly_provider,
            self.object_store,
            FakeKms(),
            budget=PostgresQueryBudgetController(
                PostgresBudgetLedger(dsn),
                case_limits={
                    BudgetResource.CALLS: int(budget["calls"]),
                    BudgetResource.ROWS: int(budget["rows"]),
                    BudgetResource.BYTES: int(budget["bytes"]),
                    BudgetResource.COST_UNITS: int(budget["cost_units"]),
                },
            ),
            owner="public-dataset-demo-worker",
        )
        self.audit_sink = ModelAuditSink(self.repository.record_model_invocation)
        self.harness = AlertTracingHarness(
            model=model,
            provider_key=provider_key,
            executor=GatewayToolExecutor(
                self.gateway.handlers(),
                required_tools={
                    tool
                    for phase in (SopPhase.PLANNING, SopPhase.REVIEWING, SopPhase.CONCLUDING)
                    for tool in GATEWAY_TOOLS_BY_PHASE[phase]
                },
            ),
            prompts=MultiRoundDemoPromptBundle.load(provider_backed=self.provider_backed),
            raw_cache=self.gateway.raw_cache,
            audit_sink=self.audit_sink,
        )
        self.runner = DeepAgentActivationRunner(self.harness, self.gateway.raw_cache)
        self.checkpoints = BoundaryCheckpointStore()
        self.activation_scheduler = ActivationScheduler(
            self.repository,
            None,
            self.checkpoints,
            owner="public-dataset-demo-scheduler",
            program=DeepAgentActivationProgram(
                self.runner,
                context_factory=self._activation_context,
                task_factory=self.gateway.task_for_activation,
            ),
            retryable_error=self._retryable_model_error,
        )
        self._model_retry_failures = 0
        self._model_retry_limit = _nonnegative_integer_env("INVST_PROVIDER_MODEL_RETRY_LIMIT", 2)
        self._lock = RLock()

    @classmethod
    def from_environment(
        cls,
        *,
        model: BaseChatModel,
        provider_key: str,
        project_root: Path,
        evaluation_profile: str | None = None,
        provider_ports: ProviderRuntimePorts | None = None,
        provider_alert_ref: str | None = None,
    ) -> "PublicDatasetDemoRuntime":
        dsn = os.getenv(
            "INVST_DEMO_POSTGRES_DSN",
            "postgresql://invst:invst-dev-only@127.0.0.1:5432/invst",
        ).strip()
        if not dsn:
            raise RuntimeError("INVST_DEMO_POSTGRES_DSN cannot be empty")
        return cls(
            dsn=dsn,
            model=model,
            provider_key=provider_key,
            project_root=project_root,
            evaluation_profile=evaluation_profile,
            provider_ports=provider_ports,
            provider_alert_ref=provider_alert_ref,
        )

    def _offline_dataset(self) -> PublicDatasetProjection:
        if self.provider_backed or self._dataset is None:
            raise RuntimeError("offline dataset fixture is inaccessible in provider mode")
        return self._dataset

    @property
    def dataset(self) -> PublicDatasetProjection:
        """Compatibility view available only to the isolated offline regression."""

        return self._offline_dataset()

    def _provider_budget(self) -> dict[str, int]:
        return {
            "calls": _integer_env("INVST_PROVIDER_CASE_CALL_LIMIT", 24),
            "rows": _integer_env("INVST_PROVIDER_CASE_ROW_LIMIT", 100_000),
            "bytes": _integer_env("INVST_PROVIDER_CASE_BYTE_LIMIT", 268_435_456),
            "cost_units": _integer_env("INVST_PROVIDER_CASE_COST_LIMIT", 1_024),
        }

    def _retryable_model_error(self, error: Exception) -> bool:
        retryable = _is_retryable_model_error(error)
        if self.provider_backed and not retryable:
            self.evaluation_state = "FAILED"
            self.evaluation_failure_reason = type(error).__name__
        if not retryable:
            return False
        if not self.provider_backed:
            return True
        self._model_retry_failures += 1
        allowed = self._model_retry_failures <= self._model_retry_limit
        if not allowed:
            self.evaluation_state = "FAILED"
            self.evaluation_failure_reason = "MODEL_PROVIDER_RETRIES_EXHAUSTED"
        return allowed

    def _provider_query_history(self) -> tuple[dict[str, Any], ...]:
        history = getattr(self.readonly_provider, "scan_history", ())
        return tuple(dict(item) for item in history if isinstance(item, Mapping))

    @property
    def alert_ref(self) -> str:
        if self.provider_backed:
            assert self.provider_alert is not None
            return str(self.provider_alert.alert_ref)
        return str(self._offline_dataset().alert["ref"])

    @property
    def provider_baseline_id(self) -> str:
        if self.provider_backed:
            assert self.provider_baseline is not None
            return str(self.provider_baseline.provider_baseline_ref)
        dataset = self._offline_dataset()
        return f"{dataset.provenance['id']}@{dataset.provenance['commit']}:authorized-readonly-v1"

    def start_investigation(
        self,
        *,
        thread_id: str,
        user_question: str = "",
        alert_ref: str | None = None,
        evaluation_profile: str | None = None,
    ) -> DemoInvestigationStart:
        """Create or recover the canonical case without running an Agent activation."""

        if alert_ref is not None and alert_ref != self.alert_ref:
            raise ValueError(f"unknown or unauthorized alert_ref: {alert_ref}")
        requested_profile = (
            self.evaluation_profile
            if evaluation_profile is None
            else AgentEvaluationProfile.parse(evaluation_profile)
        )
        if requested_profile is not self.evaluation_profile:
            raise RuntimeError("runtime profile cannot switch between provider and offline")
        with self._lock:
            if self.provider_backed:
                assert self.provider_alert is not None
                assert self.evaluation_service is not None
                launched = self.evaluation_service.start_evaluation(
                    StartEvaluationCommand(
                        provider_baseline_ref=self.provider_alert.provider_baseline_ref,
                        alert_ref=self.provider_alert.alert_ref,
                        alert_descriptor_digest=self.provider_alert.descriptor_digest,
                        idempotency_key=f"provider-start:{thread_id}",
                    )
                )
                if launched.evaluation.state is EvaluationRunState.INVALID:
                    reasons = ",".join(
                        item.value for item in launched.evaluation.validity.reason_codes
                    )
                    raise RuntimeError(f"provider evaluation launch is INVALID: {reasons}")
                return DemoInvestigationStart(
                    task_id=launched.evaluation.task_id,
                    case_id=launched.evaluation.case_id,
                    next_step="activation",
                    evaluation_run_id=launched.evaluation.evaluation_run_id,
                )
            supervisor = self._supervisor(thread_id)
            reason = user_question.strip() or (
                f"Investigate structured alert {self.alert_ref} under provider baseline "
                f"{self.provider_baseline_id}"
            )
            started = supervisor.start_alert_tracing(self._start_request(thread_id, reason))
            status = supervisor.check_alert_tracing(started.task_id)
            return DemoInvestigationStart(
                task_id=started.task_id,
                case_id=started.case_id,
                next_step=(
                    "finalize" if status.lifecycle_status.value == "TERMINAL" else "activation"
                ),
                evaluation_run_id=None,
            )

    def workbench_snapshot(self, case_id: UUID) -> dict[str, Any]:
        """Return a UI-safe canonical tree/graph/Receipt snapshot for one streamed boundary."""

        with self._lock:
            case = dict(self.repository.case_snapshot(case_id))
            commit_id = UUID(str(case["current_commit_id"]))
            tree = self.repository.investigation_tree_at_commit(case_id, commit_id)
            graph = self.repository.canonical_graph_at_commit(case_id, commit_id)
            receipts = []
            for item in self.repository.receipts_for_case(case_id):
                receipts.append(
                    {
                        "receipt_id": item["receipt_id"],
                        "round_id": item["round_id"],
                        "round_no": item["round_no"],
                        "action_id": item["action_id"],
                        "attempt_id": item["attempt_id"],
                        "record_count": item["record_count"],
                        "validation_status": item["validation_status"],
                        "record_index": item["record_index"],
                    }
                )
            safe = {
                "contract_version": "investigation-workbench-snapshot.v1",
                "provider_baseline_id": self.provider_baseline_id,
                "provider_backed": self.provider_backed,
                "case": {
                    "case_id": case["case_id"],
                    "state_version": case["state_version"],
                    "lifecycle_status": case["lifecycle_status"],
                    "sop_phase": case["sop_phase"],
                    "current_commit_id": case["current_commit_id"],
                    "allowed_time_start": case["allowed_time_start"],
                    "allowed_time_end": case["allowed_time_end"],
                },
                "tree": tree,
                "graph": graph,
                "receipts": receipts,
                "provider_queries": [
                    item
                    for item in self._provider_query_history()
                    if item.get("case_id") == str(case_id)
                ],
            }
            return json.loads(json.dumps(safe, ensure_ascii=False, default=str))

    def _activation_context(
        self, activation: Mapping[str, Any], case: Mapping[str, Any]
    ) -> ActivationRuntimeContext:
        case_id = UUID(str(case["case_id"]))
        task = self.gateway.task_for_activation(case_id)
        return ActivationRuntimeContext(
            case_id=case_id,
            activation_id=UUID(str(activation["activation_id"])),
            state_provider=RepositoryStateProvider(
                self.repository,
                activation_id=UUID(str(activation["activation_id"])),
                excluded_tools_by_phase=(
                    {SopPhase.REVIEWING: frozenset({GatewayToolName.GET_ASSET_SEMANTICS.value})}
                    if self.provider_backed
                    else None
                ),
            ),
            model_steps_remaining=self.activation_model_steps,
            tool_calls_remaining=self.activation_tool_calls,
            wall_time_ms_remaining=self.activation_wall_time_ms,
            expected_state_version=int(case["state_version"]),
            envelope_builder=RepositoryRuntimeEnvelopeBuilder(
                repository=self.repository,
                activation=activation,
                asset_context=AssetContext(
                    mode=AssetMode.APPROVED,
                    strategy_version_ref=self.fixture.strategy_version_ref,
                ),
                task=(
                    {
                        "instruction": task,
                        "provider_baseline_ref": self.provider_baseline_id,
                        "alert_ref": self.alert_ref,
                    }
                    if self.provider_backed
                    else {
                        "instruction": task,
                        "demo_dataset": self._offline_dataset().provenance,
                    }
                ),
                input_token_limit=self.input_token_limit,
                output_token_limit=self.output_token_limit,
                raw_record_limit=20,
            ),
        )

    def run_activation_step(self, *, case_id: UUID, activation_no: int) -> DemoActivationProgress:
        """Run exactly one Wakeup-owned Deep Agent activation and expose safe control metadata."""

        with self._lock:
            execution = self.activation_scheduler.run_next_activation_with_result(case_id=case_id)
            if execution is None:
                raise RuntimeError("demo investigation has no pending Wakeup for this case")
            input_phase = execution.input_phase
            input_trace = (
                f"activation:{activation_no}:{input_phase}:v{execution.input_state_version}",
            )
            if execution.reason_code.startswith("RETRY:"):
                return DemoActivationProgress(
                    activation_id=execution.activation_id,
                    activation_no=activation_no,
                    input_phase=input_phase,
                    output_phase=execution.output_phase,
                    state_version=execution.state_version,
                    disposition="YIELDED",
                    reason_code=execution.reason_code,
                    committed_rounds=self.repository.committed_round_count(case_id),
                    receipt_count=len(self.repository.receipts_for_case(case_id)),
                    next_step="activation",
                    trace=(
                        *input_trace,
                        f"activation-retry:RETRY:{execution.reason_code.removeprefix('RETRY:')}",
                    ),
                )
            self._model_retry_failures = 0
            current = dict(self.repository.case_snapshot(case_id))
            output_phase = str(current["sop_phase"])
            next_step: DemoNextStep
            if current["lifecycle_status"] == "TERMINAL":
                next_step = "finalize"
            elif output_phase == "QUERYING":
                next_step = "worker"
            else:
                next_step = "activation"
            disposition = execution.disposition
            return DemoActivationProgress(
                activation_id=execution.activation_id,
                activation_no=activation_no,
                input_phase=input_phase,
                output_phase=output_phase,
                state_version=int(current["state_version"]),
                disposition=disposition,
                reason_code=execution.reason_code,
                committed_rounds=self.repository.committed_round_count(case_id),
                receipt_count=len(self.repository.receipts_for_case(case_id)),
                next_step=next_step,
                trace=(
                    *input_trace,
                    f"activation-final:{disposition}:{execution.reason_code}",
                ),
            )

    def run_worker_step(self, *, case_id: UUID) -> DemoWorkerProgress:
        """Execute one case-scoped read-only QueryAction and persist its Receipt/Wakeup."""

        with self._lock:
            try:
                barrier = self.query_worker.run_next_action(case_id=case_id)
            except Exception as error:
                if self.provider_backed:
                    self.evaluation_state = "FAILED"
                    self.evaluation_failure_reason = f"PROVIDER_QUERY:{type(error).__name__}"
                raise
            if barrier is None:
                raise RuntimeError("demo investigation has no pending QueryAction for this case")
            receipt = dict(self.repository.receipt_for_case(case_id))
            case = dict(self.repository.case_snapshot(case_id))
            return DemoWorkerProgress(
                round_no=int(receipt["round_no"]),
                round_id=receipt["round_id"],
                action_id=receipt["action_id"],
                attempt_id=receipt["attempt_id"],
                receipt_id=receipt["receipt_id"],
                record_count=int(receipt["record_count"]),
                wakeup_kind=str(barrier["kind"]),
                state_version=int(case["state_version"]),
                next_step="activation",
                trace=(f"worker:{barrier['kind']}",),
            )

    def result_for(
        self,
        *,
        task_id: UUID,
        case_id: UUID,
        activation_count: int,
        phase_trace: tuple[str, ...],
    ) -> DemoInvestigationResult:
        """Read the terminal report and assemble UI-safe derived artifacts."""

        with self._lock:
            report = self.repository.report(task_id)
            if report is None:
                raise RuntimeError("canonical investigation report is not ready")
            receipts = tuple(dict(item) for item in self.repository.receipts_for_case(case_id))
            invocation_count = len(
                [item for item in self.audit_sink.records() if item.case_id == case_id]
            )
            model_evaluation = self._evaluate_unknown_evidence_model(
                case_id=case_id,
                report=report,
            )
            if self.evaluation_repository is not None:
                self.evaluation_repository.finalize_evaluation(
                    case_id=case_id,
                    valid_model_invocation_count=invocation_count,
                )
            return DemoInvestigationResult(
                task_id=task_id,
                case_id=case_id,
                report=report,
                activation_count=activation_count,
                committed_rounds=self.repository.committed_round_count(case_id),
                receipts=receipts,
                phase_trace=phase_trace,
                model_invocations=invocation_count,
                model_evaluation=model_evaluation,
            )

    def finalize_provider_failure(self, *, case_id: UUID) -> None:
        """Seal a failed provider EvaluationRun without any offline continuation."""

        if self.evaluation_repository is None:
            return
        invocation_count = len(
            [item for item in self.audit_sink.records() if item.case_id == case_id]
        )
        self.evaluation_repository.finalize_evaluation(
            case_id=case_id,
            valid_model_invocation_count=invocation_count,
            invalid_reasons=(EvaluationInvalidReason.MODEL_PROVIDER_FAILED,),
            failed=True,
        )

    def investigate(self, *, thread_id: str, user_question: str) -> DemoInvestigationResult:
        """Compatibility driver for non-streaming callers, built from the same observable steps."""

        started = self.start_investigation(thread_id=thread_id, user_question=user_question)
        trace: list[str] = []
        activation_count = 0
        next_step = started.next_step
        for _ in range(self.max_scheduler_steps):
            if next_step == "finalize":
                break
            if next_step == "activation":
                activation_count += 1
                activation = self.run_activation_step(
                    case_id=started.case_id, activation_no=activation_count
                )
                trace.extend(activation.trace)
                next_step = activation.next_step
                continue
            worker = self.run_worker_step(case_id=started.case_id)
            trace.extend(worker.trace)
            next_step = worker.next_step
        else:
            raise TimeoutError("public dataset investigation exceeded bounded scheduler steps")
        return self.result_for(
            task_id=started.task_id,
            case_id=started.case_id,
            activation_count=activation_count,
            phase_trace=tuple(trace),
        )

    def _supervisor(self, thread_id: str) -> SupervisorFacade:
        return SupervisorFacade(
            self.repository,
            deployment_id=self.fixture.deployment_id,
            main_thread_id=f"deep-agents-ui:{thread_id}",
        )

    def ui_files(self, result: DemoInvestigationResult) -> dict[str, str]:
        files = {} if self.provider_backed else self._offline_dataset().ui_files()
        dataset_id = (
            self.provider_baseline.dataset_id
            if self.provider_backed and self.provider_baseline is not None
            else self._offline_dataset().provenance["id"]
        )
        budget = self._provider_budget() if self.provider_backed else self._offline_dataset().budget
        files["/investigation/multiround-trace.json"] = json.dumps(
            {
                "task_id": str(result.task_id),
                "case_id": str(result.case_id),
                "dataset_id": dataset_id,
                "budget": budget,
                "activation_count": result.activation_count,
                "committed_rounds": result.committed_rounds,
                "receipt_ids": [str(item["receipt_id"]) for item in result.receipts],
                "phase_trace": result.phase_trace,
                "model_invocations": result.model_invocations,
                "unknown_evidence_model_evaluation": result.model_evaluation,
                "provider_queries": [
                    item
                    for item in self._provider_query_history()
                    if item.get("case_id") == str(result.case_id)
                ],
                "pressure_scans": [
                    item
                    for item in self._provider_query_history()
                    if item.get("case_id") == str(result.case_id)
                    and item.get("contract_version") == "dedale-pressure-scan.v1"
                ],
            },
            ensure_ascii=False,
            indent=2,
        )
        return files

    def format_report(self, result: DemoInvestigationResult) -> str:
        report = result.report
        entity_chain = " -> ".join(item.display_value for item in report.main_path.entities)
        relation_chain = " -> ".join(item.relation_type for item in report.main_path.relations)
        limitations = "\n".join(f"- {item}" for item in self.gateway._known_coverage_limits())
        dataset_title = (
            self.provider_baseline.dataset_id
            if self.provider_backed and self.provider_baseline is not None
            else self._offline_dataset().provenance["title"]
        )
        evaluation = result.model_evaluation
        model_summary = self.gateway._last_summary.get(
            result.case_id, "No model summary persisted."
        )
        return (
            "## Multi-round investigation complete\n\n"
            f"- Dataset: {dataset_title}\n"
            f"- Task: `{result.task_id}`\n"
            f"- Case: `{result.case_id}`\n"
            f"- Deep Agent activations: **{result.activation_count}**\n"
            f"- Evidence rounds committed: **{result.committed_rounds}**\n"
            f"- Query Receipts: **{len(result.receipts)}**\n"
            f"- Model invocations: **{result.model_invocations}**\n\n"
            f"- Unknown-evidence evaluation: **{evaluation['status']}** "
            f"(entity F1 {evaluation['entity_f1']:.2f}, evidence F1 "
            f"{evaluation['evidence_f1']:.2f})\n\n"
            "### Primary evidence path\n\n"
            f"`{entity_chain}`\n\n"
            f"Relations: `{relation_chain}`\n\n"
            f"{model_summary}\n\n"
            "Every relation above is bound to canonical PostgreSQL ObservedFact rows and "
            "Receipt-backed QueryAction results. The model chooses its own Intents, evidence "
            "candidates, and conclusion path; hidden truth is scored only after the report.\n\n"
            "### Evidence limits\n\n"
            f"{limitations}\n"
        )

    def _evaluate_unknown_evidence_model(
        self, *, case_id: UUID, report: AlertTracingReport
    ) -> dict[str, Any]:
        if self.provider_backed:
            case = self.repository.case_snapshot(case_id)
            if case["lifecycle_status"] != "TERMINAL":
                raise RuntimeError(
                    "hidden evaluation is permitted only after formal terminal state"
                )
            invocation_count = len(
                [item for item in self.audit_sink.records() if item.case_id == case_id]
            )
            valid = invocation_count > 0
            self.evaluation_state = "TERMINAL" if valid else "INVALID"
            if not valid:
                self.evaluation_failure_reason = "MODEL_CALL_ZERO"
            truth = load_dedale_post_run_truth()
            graph = self.repository.canonical_graph_at_commit(
                case_id, UUID(str(case["current_commit_id"]))
            )
            expected_evidence = set(map(str, truth.conclusion["fact_refs"]))
            report_fact_refs = set(map(str, report.fact_refs))
            provider_actual_evidence: set[str] = set()
            for fact in graph["facts"]:
                if str(fact["fact_id"]) not in report_fact_refs:
                    continue
                normalized = fact.get("normalized_payload", {})
                provider_actual_evidence.update(map(str, normalized.get("observation_refs", [])))
                if normalized.get("observation_ref"):
                    provider_actual_evidence.add(str(normalized["observation_ref"]))

            def measures(expected: set[str], actual: set[str]) -> tuple[float, float, float]:
                true_positive = len(expected.intersection(actual))
                precision = true_positive / len(actual) if actual else 0.0
                recall = true_positive / len(expected) if expected else 1.0
                f1 = 2 * precision * recall / (precision + recall) if precision + recall else 0.0
                return precision, recall, f1

            evidence_precision, evidence_recall, evidence_f1 = measures(
                expected_evidence, provider_actual_evidence
            )
            return {
                "contract_version": "provider-post-run-hidden-evaluation.v1",
                "status": (
                    "PASS" if valid and evidence_recall > 0 else "FAIL" if valid else "INVALID"
                ),
                "provider_backed": True,
                "valid_model_invocation_count": invocation_count,
                "offline_fallback_used": False,
                "hidden_truth_exposed_to_model": False,
                "eligible_for_capability_metrics": valid,
                "reason_codes": [] if valid else ["MODEL_CALL_ZERO"],
                "evaluation_run_state": self.evaluation_state,
                "entity_precision": 0.0,
                "entity_recall": 0.0,
                "entity_f1": 0.0,
                "evidence_precision": evidence_precision,
                "evidence_recall": evidence_recall,
                "evidence_f1": evidence_f1,
                "expected_evidence_count": len(expected_evidence),
                "actual_evidence_count": len(provider_actual_evidence),
            }
        dataset = self._offline_dataset()
        case = self.repository.case_snapshot(case_id)
        graph = self.repository.canonical_graph_at_commit(
            case_id, UUID(str(case["current_commit_id"]))
        )
        node_by_ref = {str(item["ref"]): item for item in dataset.nodes}
        expected_entities = {
            str(node_by_ref[ref]["label"]).strip().lower()
            for ref in dataset.conclusion["entity_refs"]
        }
        actual_entities = {item.display_value.strip().lower() for item in report.main_path.entities}
        expected_evidence = set(map(str, dataset.conclusion["fact_refs"]))
        report_fact_refs = {str(item) for item in report.fact_refs}
        actual_evidence: set[str] = set()
        for fact in graph["facts"]:
            if str(fact["fact_id"]) not in report_fact_refs:
                continue
            payload = fact.get("normalized_payload", {})
            actual_evidence.update(map(str, payload.get("observation_refs", [])))
            if payload.get("observation_ref"):
                actual_evidence.add(str(payload["observation_ref"]))

        def measures(expected: set[str], actual: set[str]) -> tuple[float, float, float]:
            true_positive = len(expected.intersection(actual))
            precision = true_positive / len(actual) if actual else 0.0
            recall = true_positive / len(expected) if expected else 1.0
            f1 = 2 * precision * recall / (precision + recall) if precision + recall else 0.0
            return precision, recall, f1

        entity_precision, entity_recall, entity_f1 = measures(expected_entities, actual_entities)
        evidence_precision, evidence_recall, evidence_f1 = measures(
            expected_evidence, actual_evidence
        )
        forbidden_keys = {
            "action_template",
            "evidence_review_template",
            "conclusion_candidate_template",
        }
        task_template_hits = sorted(
            {
                key
                for task in self.gateway.model_visible_tasks(case_id)
                for key in forbidden_keys
                if key in json.dumps(task, ensure_ascii=False)
            }
        )
        relation_count = len(report.main_path.relations)
        passed = (
            not task_template_hits
            and entity_recall >= 0.8
            and evidence_recall >= 0.8
            and relation_count >= int(dataset.conclusion["minimum_relation_count"])
        )
        return {
            "contract_version": "unknown-evidence-model-evaluation.v1",
            "status": "PASS" if passed else "FAIL",
            "hidden_truth_exposed_to_model": False,
            "task_template_hits": task_template_hits,
            "entity_precision": entity_precision,
            "entity_recall": entity_recall,
            "entity_f1": entity_f1,
            "evidence_precision": evidence_precision,
            "evidence_recall": evidence_recall,
            "evidence_f1": evidence_f1,
            "verified_relation_count": relation_count,
            "minimum_relation_count": int(dataset.conclusion["minimum_relation_count"]),
        }

    def _fixture(self, active: Mapping[str, Any] | None) -> DemoApprovedFixture:
        del active
        scenario_ref = (
            self.provider_baseline_id
            if self.provider_backed
            else self._offline_dataset().provenance["id"]
        )
        fixture_scope = f"{scenario_ref}:{self._strategy_version_ref}"
        deployment_id = uuid5(DEMO_RUNTIME_NAMESPACE, f"deployment:{fixture_scope}")
        data_source_instance_id = (
            self.provider_alert.source_instance_ref
            if self.provider_backed and self.provider_alert is not None
            else uuid5(DEMO_RUNTIME_NAMESPACE, f"data-source:{fixture_scope}")
        )
        capability_snapshot_id = (
            self.provider_baseline.capability_snapshot_ref
            if self.provider_backed and self.provider_baseline is not None
            else uuid5(DEMO_RUNTIME_NAMESPACE, f"capability:{fixture_scope}")
        )
        autonomy_policy_version_id = uuid5(
            DEMO_RUNTIME_NAMESPACE,
            f"autonomy:{scenario_ref}:{self._strategy_version_ref}",
        )
        return DemoApprovedFixture(
            deployment_id=deployment_id,
            data_source_instance_id=data_source_instance_id,
            capability_snapshot_id=capability_snapshot_id,
            asset_bundle_version_id=uuid5(
                DEMO_RUNTIME_NAMESPACE,
                f"asset:{deployment_id}:{self._strategy_version_ref}",
            ),
            autonomy_policy_version_id=autonomy_policy_version_id,
            strategy_version_ref=self._strategy_version_ref,
            max_model_steps=self.activation_model_steps,
            max_tool_calls=self.activation_tool_calls,
            max_tokens=(262_144 if self.provider_backed else 10_000),
            max_wall_time_ms=self.activation_wall_time_ms,
        )

    def _start_request(self, thread_id: str, user_question: str) -> StartAlertTracingRequest:
        if self.provider_backed:
            assert self.provider_alert is not None
            starts = [self.provider_alert.allowed_time_range.start]
            ends = [self.provider_alert.allowed_time_range.end]
            target_entities = [
                item.model_dump(mode="json") for item in self.provider_alert.initial_entities
            ]
            alert_external_ref = f"{self.provider_alert.alert_ref}:{thread_id}"
        else:
            dataset = self._offline_dataset()
            first_frontier = dataset.evidence_rounds[0]
            if dataset.provenance["id"] == DEDALE_SCENARIO_ID:
                starts = [_parse_event_time(str(dataset.provenance["authorized_time_start"]))]
                ends = [_parse_event_time(str(dataset.provenance["authorized_time_end"]))]
            else:
                starts = [
                    _parse_event_time(str(item["timestamp"])) for item in dataset.observations
                ]
                ends = list(starts)
            target_entities = list(first_frontier["target_entities"])
            alert_external_ref = f"{dataset.provenance['id']}:{thread_id}"
        return StartAlertTracingRequest(
            alert_external_ref=alert_external_ref,
            alert_source_instance_id=self.fixture.data_source_instance_id,
            allowed_time_start=min(starts),
            allowed_time_end=max(ends),
            initial_entities=[
                InitialEntityRef(
                    entity_type=EntityType(str(entity["entity_type"])),
                    canonical_value=str(entity["canonical_value"]),
                    source_ref=str(entity["source_ref"]),
                )
                for entity in target_entities
            ],
            user_reason=user_question[:4000],
        )


def _parse_event_time(value: str) -> datetime:
    if "/" in value:
        return datetime.strptime(value, "%m/%d/%Y %I:%M:%S %p").replace(tzinfo=UTC)
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=UTC)


def _is_retryable_model_error(error: Exception) -> bool:
    """Classify transport/provider availability failures without accepting contract 4xxs."""

    return type(error).__name__ in RETRYABLE_MODEL_ERROR_NAMES


def _integer_env(name: str, default: int) -> int:
    raw = os.getenv(name, "").strip()
    if not raw:
        return default
    try:
        value = int(raw)
    except ValueError as exc:
        raise RuntimeError(f"{name} must be an integer") from exc
    if value < 1:
        raise RuntimeError(f"{name} must be >= 1")
    return value


def _boolean_env(name: str, default: bool) -> bool:
    raw = os.getenv(name, "").strip().lower()
    if not raw:
        return default
    if raw in {"1", "true", "yes", "on"}:
        return True
    if raw in {"0", "false", "no", "off"}:
        return False
    raise RuntimeError(f"{name} must be a boolean")


def _nonnegative_integer_env(name: str, default: int) -> int:
    raw = os.getenv(name, "").strip()
    if not raw:
        return default
    try:
        value = int(raw)
    except ValueError as exc:
        raise RuntimeError(f"{name} must be an integer") from exc
    if value < 0:
        raise RuntimeError(f"{name} must be >= 0")
    return value


def _dedale_scan_limit() -> int:
    raw = os.getenv("INVST_DEDALE_SCAN_BYTES", "268435456").strip()
    try:
        value = int(raw)
    except ValueError as exc:
        raise RuntimeError("INVST_DEDALE_SCAN_BYTES must be an integer") from exc
    if value < 0:
        raise RuntimeError("INVST_DEDALE_SCAN_BYTES must be >= 0")
    return value
