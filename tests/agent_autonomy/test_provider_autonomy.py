"""Semantic (answer-free) regressions for the Provider-backed Agent loop."""

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, cast
from uuid import UUID, uuid4, uuid5

import pytest
from langchain_core.callbacks import CallbackManagerForLLMRun
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from langchain_core.utils.function_calling import convert_to_openai_tool
from pydantic import Field

from invst.app.alert_tracing_agent import (
    AlertTracingHarness,
    DeepAgentActivationRunner,
    ModelAuditSink,
    RepositoryStateProvider,
)
from invst.app.alert_tracing_agent.runtime import (
    ActivationRuntimeContext,
    CanonicalAgentState,
)
from invst.app.alert_tracing_agent.tools import GatewayToolExecutor
from invst.application.ids import canonical_digest
from invst.application.ports import CanonicalRepository
from invst.contracts.autonomy import ProviderAlertDescriptor, ProviderBaselineVersion
from invst.contracts.compiler import (
    CollectionScope,
    CompiledQueryPlan,
    EstimatedUsage,
    ExpectedResultContract,
    IntentCompilerRequest,
    IntentCompilerResponse,
    IntentRefinement,
    IntentRefinementFeedback,
    QueryPlan,
    ReadOnlyProof,
    RefinementViolation,
)
from invst.contracts.enums import SopPhase
from invst.contracts.skills import RuntimeTaskEnvelope
from invst.contracts.tools import GATEWAY_TOOLS_BY_PHASE, GatewayToolName
from invst.demo.graph import OfflineDemoChatModel, _load_model, _load_provider_ports
from invst.demo.multiround import (
    DemoFileObjectStore,
    MultiRoundDemoPromptBundle,
    PublicDatasetDemoGateway,
    PublicDatasetDemoRuntime,
)


def _catalog_contracts() -> tuple[ProviderBaselineVersion, ProviderAlertDescriptor]:
    source_ref = uuid4()
    capability_ref = uuid4()
    baseline = ProviderBaselineVersion.model_validate(
        {
            "provider_baseline_ref": "provider:semantic-regression:v1",
            "provider_id": "semantic-regression-provider",
            "dataset_id": "synthetic-incident-events",
            "dataset_version": "v1",
            "catalog_version": "v1",
            "query_contract_version": "v1",
            "catalog_digest": "a" * 64,
            "capability_snapshot_ref": capability_ref,
            "query_capability_refs": ["events.search"],
            "scope_semantics_version": "v1",
            "read_only": True,
            "status": "DEPLOYED",
            "content_digest": "b" * 64,
        }
    )
    now = datetime(2030, 1, 1, tzinfo=UTC)
    descriptor = ProviderAlertDescriptor.model_validate(
        {
            "provider_baseline_ref": baseline.provider_baseline_ref,
            "alert_ref": "alert:semantic-regression",
            "alert_version": "v1",
            "descriptor_digest": "c" * 64,
            "source_instance_ref": source_ref,
            "status": "OPEN",
            "severity": "HIGH",
            "external_claim": {
                "claim_ref": "claim:semantic-regression",
                "claim_type": "THIRD_PARTY_ALERT",
                "title": "Unusual activity requires evidence-led investigation",
                "summary": "Investigate the authorized event source without assuming a path.",
                "occurred_at": now,
                "attributes": {"tenant": "regression"},
            },
            "allowed_time_range": {
                "start": now - timedelta(minutes=10),
                "end": now + timedelta(minutes=10),
            },
            "initial_entities": [
                {
                    "entity_type": "HOST",
                    "canonical_value": "seed-host",
                    "source_ref": "claim:semantic-regression",
                }
            ],
            "allowed_data_source_refs": [source_ref],
            "allowed_capability_refs": ["events.search"],
            "allowed_fields": ["timestamp", "source", "target", "activity"],
            "known_coverage_limits": ["Only the authorized time window is searchable."],
        }
    )
    return baseline, descriptor


class SemanticCompiler:
    """Test compiler that transforms semantics; it contains no expected incident answer."""

    def __init__(self, *, refine_once: bool = False) -> None:
        self.refine_once = refine_once
        self.requests: list[IntentCompilerRequest] = []

    def compile(self, request: IntentCompilerRequest) -> IntentCompilerResponse:
        self.requests.append(request)
        if self.refine_once:
            self.refine_once = False
            feedback_id = uuid5(request.intent_ref, "narrow-result-scale")
            return IntentCompilerResponse(
                root=IntentRefinementFeedback(
                    feedback=IntentRefinement(
                        feedback_id=feedback_id,
                        intent_ref=request.intent_ref,
                        code="BUDGET_ROWS",
                        violations=[
                            RefinementViolation(
                                dimension="RESULT_SCALE",
                                requested={"amount": 20},
                                allowed={"amount": 5},
                            )
                        ],
                        required_narrowing=["RESULT_SCALE"],
                        must_not_widen=["TIME", "ENTITIES", "FIELDS", "RESULT_SCALE"],
                        parent_comparison_digest="d" * 64,
                        attempt_index=1,
                    )
                )
            )
        scope = CollectionScope(
            entities=[
                f"{item.entity_type.value}:{item.canonical_value}"
                for item in request.intent.target_entities
            ],
            start=request.intent.time_semantics.start.isoformat(),
            end=request.intent.time_semantics.end.isoformat(),
            fields=list(request.intent.expected_evidence_types),
            max_results=5,
        )
        arguments = {
            "semantic_activity": request.intent.relation_or_activity,
            "semantic_entities": [item.canonical_value for item in request.intent.target_entities],
        }
        digest = canonical_digest([str(request.intent_ref), arguments, scope.model_dump()])
        return IntentCompilerResponse(
            root=CompiledQueryPlan(
                query_plan=QueryPlan(
                    plan_id=uuid5(request.intent_ref, digest),
                    intent_ref=request.intent_ref,
                    asset_ref=request.asset_ref,
                    capability_ref="events.search",
                    schema_fingerprint="e" * 64,
                    read_only_proof=ReadOnlyProof(declaration_ref="readonly:events.search"),
                    arguments=arguments,
                    collection_scope=scope,
                    expected_result_contract=ExpectedResultContract(
                        record_paths=["$[*]"], schema_ref="event-record.v1"
                    ),
                    estimated_usage=EstimatedUsage(calls=1, rows=5, bytes=4096, cost_units=1),
                    plan_digest=digest,
                )
            )
        )


class PortRepository:
    """Small canonical Repository port fake; it does not decide Agent semantics."""

    def __init__(self, phase: SopPhase = SopPhase.PLANNING) -> None:
        self.case_id = uuid4()
        self.commit_id = uuid4()
        self.deployment_id = uuid4()
        self.case = {
            "case_id": self.case_id,
            "state_version": 1,
            "sop_phase": phase.value,
            "current_commit_id": self.commit_id,
            "current_commit_seq": 1,
            "deployment_id": self.deployment_id,
            "asset_bundle_version_id": uuid4(),
            "allowed_time_start": datetime(2029, 12, 31, 23, 50, tzinfo=UTC),
            "allowed_time_end": datetime(2030, 1, 1, 0, 10, tzinfo=UTC),
        }
        self.graph: dict[str, list[dict[str, Any]]] = {
            "entities": [
                {
                    "entity_id": str(uuid4()),
                    "entity_type": "HOST",
                    "display_value": "seed-host",
                    "deployment_id": str(self.deployment_id),
                }
            ],
            "facts": [],
            "relations": [],
        }
        self.tree = {
            "contract_version": "investigation-tree.v1",
            "root": {"gap_refs": [str(uuid4())]},
            "gaps": [{"description": "Find direct activity adjacent to the current seed."}],
            "hypotheses": [],
            "branches": [],
            "completed_rounds": [],
        }
        self.receipts: list[dict[str, Any]] = []
        self.plans: list[dict[str, Any]] = []
        self.commits: list[dict[str, Any]] = []

    def case_snapshot(self, case_id: UUID) -> dict[str, Any]:
        assert case_id == self.case_id
        return dict(self.case)

    def canonical_graph_at_commit(self, case_id: UUID, commit_id: UUID) -> dict[str, Any]:
        assert case_id == self.case_id and commit_id == self.commit_id
        return self.graph

    def investigation_tree_at_commit(self, case_id: UUID, commit_id: UUID) -> dict[str, Any]:
        assert case_id == self.case_id and commit_id == self.commit_id
        return self.tree

    def committed_round_count(self, case_id: UUID) -> int:
        assert case_id == self.case_id
        return len(self.commits)

    def receipts_for_case(self, case_id: UUID) -> list[dict[str, Any]]:
        assert case_id == self.case_id
        return self.receipts

    def receipt_for_case(self, case_id: UUID) -> dict[str, Any]:
        assert case_id == self.case_id
        return self.receipts[-1]

    def plan_query(self, activation_id: UUID, query_plan: Any, **kwargs: Any) -> dict[str, Any]:
        del activation_id, kwargs
        self.plans.append(dict(query_plan))
        self.case["state_version"] += 1
        self.case["sop_phase"] = SopPhase.QUERYING.value
        return {"round_id": uuid4(), "action_id": uuid4()}

    def commit_round(self, **kwargs: Any) -> UUID:
        self.commits.append(kwargs)
        self.commit_id = uuid4()
        self.case["current_commit_id"] = self.commit_id
        self.case["state_version"] += 1
        self.case["sop_phase"] = SopPhase.PLANNING.value
        return self.commit_id

    def record_raw_evidence_access(self, **kwargs: Any) -> None:
        del kwargs


def _planning_output(
    repository: PortRepository,
    *,
    activity: str = "search direct activity adjacent to the current canonical seed",
    parent_ref: str | None = None,
    end_minute: int = 10,
) -> dict[str, Any]:
    entity = repository.graph["entities"][0]
    return {
        "contract_version": "frontier-planning-output.v1",
        "decision": "PROPOSE_INTENTS",
        "branch_assessments": [],
        "intents": [
            {
                "client_ref": f"semantic-intent-{end_minute}",
                "gap_ref": str(uuid4()),
                "target_entities": [
                    {
                        "entity_type": entity["entity_type"],
                        "canonical_value": entity["display_value"],
                        "source_ref": entity["entity_id"],
                    }
                ],
                "relation_or_activity": activity,
                "time_semantics": {
                    "start": "2029-12-31T23:50:00Z",
                    "end": f"2030-01-01T00:{end_minute:02d}:00Z",
                    "anchor_refs": [entity["entity_id"]],
                },
                "expected_evidence_types": ["DIRECT_EVENT"],
                "reason": "Resolve the current canonical gap using direct evidence.",
                "priority": 100,
                "narrowing_parent_intent_ref": parent_ref,
                "narrowing_claim": {
                    "narrowed_dimensions": ["TIME"] if parent_ref else [],
                    "unchanged_dimensions": ["ENTITIES", "FIELDS", "RESULT_SCALE"],
                },
            }
        ],
        "conclusion_request": None,
    }


class SemanticFakeChatModel(BaseChatModel):
    """Chooses a query from Tool-returned graph state, with no scenario answer table."""

    model_name: str = "semantic-autonomy-regression"
    bound_tools: tuple[dict[str, Any], ...] = ()
    tool_trace: list[str] = Field(default_factory=list)

    @property
    def _llm_type(self) -> str:
        return "semantic-autonomy-regression"

    def bind_tools(
        self,
        tools: Any,
        *,
        tool_choice: str | None = None,
        **kwargs: Any,
    ) -> BaseChatModel:
        del tool_choice, kwargs
        return self.model_copy(
            update={"bound_tools": tuple(convert_to_openai_tool(tool) for tool in tools)}
        )

    def _generate(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: CallbackManagerForLLMRun | None = None,
        **kwargs: Any,
    ) -> ChatResult:
        del stop, run_manager, kwargs
        latest: dict[str, Any] | None = None
        for message in reversed(messages):
            if isinstance(message, ToolMessage):
                latest = json.loads(str(message.content))
                break
        if latest is None:
            name = GatewayToolName.GET_CASE_SNAPSHOT.value
            args = {"selectors": [], "include": ["SUMMARY"], "max_items": 50}
        elif "canonical_tree" in latest:
            name = GatewayToolName.READ_EVIDENCE_SUBGRAPH.value
            claim = latest["external_claim"]
            args = {
                "seed_entity_refs": [claim["claim_ref"]],
                "relation_types": [],
                "max_hops": 3,
                "max_nodes": 100,
                "max_edges": 200,
            }
        else:
            entity = latest["entities"][0]
            name = GatewayToolName.SUBMIT_INVESTIGATION_INTENTS.value
            args = _planning_output_from_entity(entity)
        self.tool_trace.append(name)
        return ChatResult(
            generations=[
                ChatGeneration(
                    message=AIMessage(
                        content="",
                        tool_calls=[
                            {
                                "name": name,
                                "args": args,
                                "id": f"semantic-call-{len(self.tool_trace)}",
                                "type": "tool_call",
                            }
                        ],
                    )
                )
            ]
        )


def _planning_output_from_entity(entity: dict[str, Any]) -> dict[str, Any]:
    return {
        "contract_version": "frontier-planning-output.v1",
        "decision": "PROPOSE_INTENTS",
        "branch_assessments": [],
        "intents": [
            {
                "client_ref": "semantic-from-current-graph",
                "gap_ref": str(uuid4()),
                "target_entities": [
                    {
                        "entity_type": entity["entity_type"],
                        "canonical_value": entity["display_value"],
                        "source_ref": entity["entity_id"],
                    }
                ],
                "relation_or_activity": "search direct activity adjacent to the current graph",
                "time_semantics": {
                    "start": "2029-12-31T23:50:00Z",
                    "end": "2030-01-01T00:10:00Z",
                    "anchor_refs": [entity["entity_id"]],
                },
                "expected_evidence_types": ["DIRECT_EVENT"],
                "reason": "The current graph exposes this unresolved semantic frontier.",
                "priority": 100,
                "narrowing_parent_intent_ref": None,
                "narrowing_claim": {
                    "narrowed_dimensions": [],
                    "unchanged_dimensions": ["TIME", "ENTITIES", "RESULT_SCALE"],
                },
            }
        ],
        "conclusion_request": None,
    }


class EnvelopeBuilder:
    def build(
        self, state: CanonicalAgentState, context: ActivationRuntimeContext
    ) -> RuntimeTaskEnvelope:
        return RuntimeTaskEnvelope.model_validate(
            {
                "control": {
                    "invocation_id": uuid4(),
                    "task_id": uuid4(),
                    "subagent_thread_id": uuid4(),
                    "activation_id": state.activation_id,
                    "canonical_phase": state.phase,
                    "state_version": state.state_version,
                    "phase_contract": "frontier-planning-test.v1",
                    "autonomy_policy_version": "test-policy.v1",
                    "case_id": state.case_id,
                    "commit_id": state.commit_id,
                    "tree_version": 1,
                    "graph_version": 1,
                    "asset_context": {"mode": "APPROVED"},
                    "access_scope": {
                        "deployment_id": uuid4(),
                        "data_source_instance_ids": [uuid4()],
                        "allowed_time_range": {
                            "start": datetime.now(UTC) - timedelta(hours=1),
                            "end": datetime.now(UTC),
                        },
                    },
                    "budget": {
                        "input_tokens_remaining": 1000,
                        "output_tokens_max": 500,
                        "context_tool_calls_remaining": context.tool_calls_remaining,
                        "raw_records_remaining": 20,
                    },
                    "allowed_actions": [],
                    "activation_budget": {
                        "model_steps_remaining": context.model_steps_remaining,
                        "tool_calls_remaining": context.tool_calls_remaining,
                        "wall_time_ms_remaining": context.wall_time_ms_remaining,
                    },
                    "task": {"instruction": "Investigate from current canonical state."},
                    "output_schema": "activation-final.v1",
                }
            }
        )


def _gateway(
    repository: PortRepository,
    compiler: SemanticCompiler,
    object_store: DemoFileObjectStore,
) -> PublicDatasetDemoGateway:
    baseline, descriptor = _catalog_contracts()
    return PublicDatasetDemoGateway(
        repository=cast(CanonicalRepository, repository),
        dataset=None,
        object_store=object_store,
        strategy_version_ref="provider-autonomous-v1",
        provider_backed=True,
        provider_baseline=baseline,
        provider_alert=descriptor,
        compiler=compiler,
        provider_budget={"calls": 4, "rows": 20, "bytes": 16_384, "cost_units": 4},
        minimum_relation_count=1,
    )


def _context(repository: PortRepository, activation_id: UUID) -> ActivationRuntimeContext:
    return ActivationRuntimeContext(
        case_id=repository.case_id,
        activation_id=activation_id,
        state_provider=RepositoryStateProvider(
            cast(CanonicalRepository, repository), activation_id=activation_id
        ),
        model_steps_remaining=8,
        tool_calls_remaining=12,
        wall_time_ms_remaining=30_000,
        expected_state_version=int(repository.case["state_version"]),
        envelope_builder=EnvelopeBuilder(),
    )


def test_semantic_fake_model_plans_from_current_canonical_graph(tmp_path: Path) -> None:
    repository = PortRepository()
    compiler = SemanticCompiler()
    gateway = _gateway(repository, compiler, DemoFileObjectStore(tmp_path / "raw"))
    executor = GatewayToolExecutor(
        gateway.handlers(), required_tools=GATEWAY_TOOLS_BY_PHASE[SopPhase.PLANNING]
    )
    model = SemanticFakeChatModel()
    harness = AlertTracingHarness(
        model=model,
        provider_key="semanticfakechatmodel:semantic-autonomy-regression",
        executor=executor,
        prompts=MultiRoundDemoPromptBundle.load(provider_backed=True),
        raw_cache=gateway.raw_cache,
        audit_sink=ModelAuditSink(),
    )
    runner = DeepAgentActivationRunner(harness, gateway.raw_cache)
    activation_id = uuid4()
    task = gateway.task_for_activation(repository.case_id)
    for forbidden in (
        "evidence_rounds",
        "expected_observation",
        "hidden_conclusion",
        "dataset_round",
    ):
        assert forbidden not in task

    final = runner.run(
        task=task,
        context=_context(repository, activation_id),
    )

    assert final.disposition.value == "YIELDED"
    assert model.tool_trace == [
        GatewayToolName.GET_CASE_SNAPSHOT.value,
        GatewayToolName.READ_EVIDENCE_SUBGRAPH.value,
        GatewayToolName.SUBMIT_INVESTIGATION_INTENTS.value,
    ]
    assert compiler.requests[0].intent.target_entities[0].canonical_value == "seed-host"
    rendered_plan = json.dumps(repository.plans[0], sort_keys=True)
    for forbidden in ("evidence_round", "dataset_round", "observation_ref", "hidden"):
        assert forbidden not in rendered_plan


def test_refinement_duplicate_and_declining_budget_are_typed(tmp_path: Path) -> None:
    repository = PortRepository()
    compiler = SemanticCompiler(refine_once=True)
    gateway = _gateway(repository, compiler, DemoFileObjectStore(tmp_path / "raw"))
    activation_id = uuid4()
    context = _context(repository, activation_id)

    refine = gateway.submit_intents(_planning_output(repository), context)
    assert refine["error_code"] == "INTENT_REFINEMENT_REQUIRED"
    assert repository.plans == []
    parent_ref = refine["intent_ref"]

    narrowed = _planning_output(repository, parent_ref=parent_ref, end_minute=5)
    accepted = gateway.submit_intents(narrowed, context)
    assert accepted["accepted"] is True
    assert accepted["budget_remaining"]["calls"] == 4

    repository.case["sop_phase"] = SopPhase.PLANNING.value
    duplicate = gateway.submit_intents(narrowed, context)
    assert duplicate["error_code"] == "DUPLICATE_QUERY"

    repository.receipts.append({"record_count": 2, "byte_count": 100, "receipt_id": uuid4()})
    remaining = gateway._budget_remaining(repository.case_id)
    assert remaining == {"calls": 3, "rows": 18, "bytes": 16_284, "cost_units": 3}


def test_provider_conclusion_requires_tree_convergence_and_connected_evidence(
    tmp_path: Path,
) -> None:
    repository = PortRepository()
    gateway = _gateway(repository, SemanticCompiler(), DemoFileObjectStore(tmp_path / "raw"))
    fact_id = uuid4()
    target_id = uuid4()
    repository.graph["entities"].append(
        {
            "entity_id": str(target_id),
            "entity_type": "HOST",
            "display_value": "target-host",
            "deployment_id": str(repository.deployment_id),
        }
    )
    repository.graph["facts"].append(
        {
            "fact_id": str(fact_id),
            "event_time": "2030-01-01T00:00:00Z",
        }
    )
    repository.graph["relations"].append(
        {
            "relation_id": str(uuid4()),
            "from_entity_id": repository.graph["entities"][0]["entity_id"],
            "to_entity_id": str(target_id),
            "support_fact_ids": [str(fact_id)],
        }
    )
    repository.tree.update(
        {
            "conclusion_ready": False,
            "gaps": [{"status": "OPEN", "description": "follow the remaining pivot"}],
        }
    )

    assert gateway._conclusion_ready(repository.case_id) is False
    repository.tree.update(
        {
            "conclusion_ready": True,
            "gaps": [{"status": "FILLED", "description": "pivot resolved"}],
        }
    )
    assert gateway._conclusion_ready(repository.case_id) is True


def test_empty_receipt_must_be_read_before_review(tmp_path: Path) -> None:
    repository = PortRepository(SopPhase.REVIEWING)
    object_store = DemoFileObjectStore(tmp_path / "raw")
    metadata = object_store.put_immutable(key="empty", payload=b"[]")
    receipt_id = uuid4()
    repository.receipts.append(
        {
            "receipt_id": receipt_id,
            "round_id": uuid4(),
            "record_count": 0,
            "byte_count": 2,
            "record_index": [],
            "internal_object_locator": metadata["internal_object_locator"],
            "asset_source_mode": "APPROVED",
            "asset_version_or_candidate_digest": "asset-v1",
        }
    )
    gateway = _gateway(repository, SemanticCompiler(), object_store)
    activation_id = uuid4()
    context = _context(repository, activation_id)
    review = {
        "contract_version": "evidence-review-output.v1",
        "receipt_refs": [str(receipt_id)],
        "observation_candidates": [],
        "external_claim_candidates": [],
        "semantic_inferences": [],
        "coverage": {"reviewed_record_selectors": [], "skipped": []},
    }

    rejected = gateway.submit_evidence_review(review, context)
    assert rejected["error_code"] == "CURRENT_RECEIPT_NOT_READ"

    raw = gateway.read_raw_fragment(
        {
            "receipt_id": str(receipt_id),
            "record_selectors": [],
            "field_paths": [],
            "purpose": "NORMALIZE_EVENT",
        },
        context,
    )
    assert raw["record_count"] == 0 and raw["field_digests"] == {}
    accepted = gateway.submit_evidence_review(review, context)
    assert accepted["accepted"] is True


def test_provider_review_closes_tree_when_current_gap_and_graph_are_complete(
    tmp_path: Path,
) -> None:
    repository = PortRepository(SopPhase.REVIEWING)
    fact_id = uuid4()
    target_id = uuid4()
    repository.graph["facts"].append(
        {"fact_id": str(fact_id), "event_time": "2030-01-01T00:00:00Z"}
    )
    repository.graph["relations"].append(
        {
            "relation_id": str(uuid4()),
            "from_entity_id": repository.graph["entities"][0]["entity_id"],
            "to_entity_id": str(target_id),
            "support_fact_ids": [str(fact_id)],
        }
    )
    current_gap_ref = uuid4()
    repository.tree["gaps"] = [
        {
            "gap_ref": str(current_gap_ref),
            "status": "PLANNED",
            "description": "Resolve the current evidence frontier.",
        }
    ]

    object_store = DemoFileObjectStore(tmp_path / "raw")
    metadata = object_store.put_immutable(key="complete-empty", payload=b"[]")
    receipt_id = uuid4()
    round_id = uuid4()
    repository.receipts.append(
        {
            "receipt_id": receipt_id,
            "round_id": round_id,
            "record_count": 0,
            "byte_count": 2,
            "record_index": [],
            "internal_object_locator": metadata["internal_object_locator"],
            "asset_source_mode": "APPROVED",
            "asset_version_or_candidate_digest": "asset-v1",
        }
    )
    gateway = _gateway(repository, SemanticCompiler(), object_store)
    gateway._planning_outputs[(repository.case_id, round_id)] = {
        "intents": [{"gap_ref": str(current_gap_ref)}]
    }
    context = _context(repository, uuid4())
    gateway.read_raw_fragment(
        {
            "receipt_id": str(receipt_id),
            "record_selectors": [],
            "field_paths": [],
            "purpose": "NORMALIZE_EVENT",
        },
        context,
    )

    accepted = gateway.submit_evidence_review(
        {
            "contract_version": "evidence-review-output.v1",
            "receipt_refs": [str(receipt_id)],
            "observation_candidates": [],
            "external_claim_candidates": [],
            "semantic_inferences": [],
            "coverage": {"reviewed_record_selectors": [], "skipped": []},
        },
        context,
    )

    assert accepted["accepted"] is True
    assert repository.commits[-1]["continue_investigation"] is False
    assert repository.commits[-1]["graph"] == {
        "entities": [],
        "facts": [],
        "relations": [],
    }


def test_review_uses_issued_field_digests_and_keeps_unbound_inference_out_of_graph(
    tmp_path: Path,
) -> None:
    repository = PortRepository(SopPhase.REVIEWING)
    object_store = DemoFileObjectStore(tmp_path / "raw")
    record = {
        "timestamp": "2030-01-01T00:00:00Z",
        "source": "seed-host",
        "target": "peer-host",
        "activity": "connection",
    }
    metadata = object_store.put_immutable(key="one-record", payload=json.dumps([record]).encode())
    receipt_id = uuid4()
    repository.receipts.append(
        {
            "receipt_id": receipt_id,
            "round_id": uuid4(),
            "record_count": 1,
            "byte_count": int(metadata["size_bytes"]),
            "record_index": [{"record_selector": "record:0"}],
            "internal_object_locator": metadata["internal_object_locator"],
            "asset_source_mode": "APPROVED",
            "asset_version_or_candidate_digest": "asset-v1",
        }
    )
    gateway = _gateway(repository, SemanticCompiler(), object_store)
    context = _context(repository, uuid4())
    raw = gateway.read_raw_fragment(
        {
            "receipt_id": str(receipt_id),
            "record_selectors": ["record:0"],
            "field_paths": ["$.timestamp", "$.source", "$.target", "$.activity"],
            "purpose": "NORMALIZE_EVENT",
        },
        context,
    )

    def binding(path: str) -> dict[str, Any]:
        return {
            "receipt_id": str(receipt_id),
            "record_selector": "record:0",
            "field_path": path,
            "raw_value_digest": raw["field_digests"][f"record:0:{path}"],
        }

    review = {
        "contract_version": "evidence-review-output.v1",
        "receipt_refs": [str(receipt_id)],
        "observation_candidates": [
            {
                "candidate_ref": "candidate:direct-connection",
                "fact_type": "NETWORK_EVENT",
                "event_time": record["timestamp"],
                "event_time_binding": binding("$.timestamp"),
                "entities": [
                    {
                        "role": "SOURCE",
                        "entity_type": "HOST",
                        "canonical_value": record["source"],
                        "bindings": [binding("$.source")],
                    },
                    {
                        "role": "DESTINATION",
                        "entity_type": "HOST",
                        "canonical_value": record["target"],
                        "bindings": [binding("$.target")],
                    },
                ],
                "attributes": [
                    {
                        "name": "activity",
                        "value": record["activity"],
                        "bindings": [binding("$.activity")],
                    }
                ],
                "observed_relations": [
                    {
                        "relation_type": "COMMUNICATED_WITH",
                        "from_entity_index": 0,
                        "to_entity_index": 1,
                        "relation_basis": "DIRECT_RECORD",
                        "bindings": [binding("$.activity")],
                    }
                ],
                "candidate_asset_source": {
                    "mode": "APPROVED",
                    "asset_ref": "asset-v1",
                    "digest_or_version": "asset-v1",
                },
                "normalization_note": "Direct fields only.",
            }
        ],
        "external_claim_candidates": [],
        "semantic_inferences": [
            {
                "inference_type": "POSSIBLE_CAUSAL_LINK",
                "statement": "The connection may be part of a broader sequence.",
                "supporting_raw_bindings": [],
                "suggested_gap": "Seek another directly observed adjacent event.",
                "confidence": "LOW",
            }
        ],
        "coverage": {"reviewed_record_selectors": ["record:0"], "skipped": []},
    }
    tampered = json.loads(json.dumps(review))
    tampered["observation_candidates"][0]["event_time_binding"]["raw_value_digest"] = "0" * 64
    rejected = gateway.submit_evidence_review(tampered, context)
    assert rejected["error_code"] == "RAW_BINDING_REJECTED"

    accepted = gateway.submit_evidence_review(review, context)
    assert accepted["accepted"] is True
    committed = repository.commits[-1]
    assert len(committed["graph"]["facts"]) == 1
    assert len(committed["graph"]["relations"]) == 1
    assert "broader sequence" not in json.dumps(committed["graph"], default=str)
    assert committed["evidence_review_output"]["semantic_inferences"]


def test_provider_entry_and_retry_exhaustion_never_fall_back_offline(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("INVST_DEMO_MODE", "offline")
    with pytest.raises(RuntimeError, match="restricted"):
        _load_model("provider")
    monkeypatch.delenv("INVST_PROVIDER_PORT_FACTORY", raising=False)
    with pytest.raises(RuntimeError, match="PORT_FACTORY"):
        _load_provider_ports()

    runtime = object.__new__(PublicDatasetDemoRuntime)
    runtime.provider_backed = True
    runtime._model_retry_failures = 0
    runtime._model_retry_limit = 1
    retryable = type("APIConnectionError", (Exception,), {})
    assert runtime._retryable_model_error(retryable("first")) is True
    assert runtime._retryable_model_error(retryable("exhausted")) is False
    assert runtime.evaluation_state == "FAILED"
    assert runtime.evaluation_failure_reason == "MODEL_PROVIDER_RETRIES_EXHAUSTED"
    assert not isinstance(OfflineDemoChatModel(), type(runtime))
