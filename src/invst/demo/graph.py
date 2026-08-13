# pyright: reportIncompatibleMethodOverride=false
"""LangGraph Agent Server adapter for the archived Deep Agents debug UI.

The production harness operates on one host-owned activation at a time.  This
module supplies the small thread-to-activation adapter required by the generic
LangGraph UI without widening the production agent's authority.
"""

import asyncio
import copy
import json
import operator
import os
import re
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Annotated, Any, NotRequired
from uuid import UUID, uuid4, uuid5

import httpx
from langchain_core.callbacks import CallbackManagerForLLMRun
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, SystemMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatGenerationChunk, ChatResult
from langchain_core.runnables import Runnable, RunnableConfig, RunnableLambda
from langchain_core.tools import BaseTool
from langchain_core.utils.function_calling import convert_to_openai_tool
from langchain_openai import ChatOpenAI
from langgraph.graph import END, START, MessagesState, StateGraph

from invst.app.alert_tracing_agent import (
    AgentEvaluationProfile,
    ProviderRuntimePorts,
    load_provider_runtime_ports,
)
from invst.contracts.tools import GatewayToolName
from invst.demo.multiround import PublicDatasetDemoRuntime


class DemoState(MessagesState):
    """State fields consumed by deep-agents-ui."""

    alert_ref: NotRequired[str]
    evaluation_profile: NotRequired[str]
    evaluation_run_id: NotRequired[str | None]
    provider_baseline_id: NotRequired[str]
    investigation: NotRequired[dict[str, Any]]
    files: NotRequired[dict[str, str]]
    todos: NotRequired[list[dict[str, Any]]]
    task_id: NotRequired[str]
    case_id: NotRequired[str]
    activation_count: NotRequired[int]
    next_step: NotRequired[str]
    progress: Annotated[list[dict[str, Any]], operator.add]
    phase_trace: Annotated[list[str], operator.add]


class OfflineDemoChatModel(BaseChatModel):
    """Credential-free scripted model that exercises the real multi-round harness."""

    model_name: str = "invst-offline-demo"
    bound_tools: tuple[dict[str, Any], ...] = ()

    @property
    def _llm_type(self) -> str:
        return "invst-offline-demo"

    @property
    def _identifying_params(self) -> dict[str, Any]:
        return {"model_name": self.model_name}

    def bind_tools(
        self,
        tools: Sequence[dict[str, Any] | type | Any],
        *,
        tool_choice: str | None = None,
        **kwargs: Any,
    ) -> BaseChatModel:
        del tool_choice, kwargs
        formatted = tuple(convert_to_openai_tool(tool) for tool in tools)
        return self.model_copy(update={"bound_tools": formatted})

    def _generate(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: CallbackManagerForLLMRun | None = None,
        **kwargs: Any,
    ) -> ChatResult:
        del stop, run_manager, kwargs
        tool_names = {str(item.get("function", {}).get("name")): item for item in self.bound_tools}
        system = next(
            (
                str(message.content)
                for message in reversed(messages)
                if isinstance(message, SystemMessage)
            ),
            "",
        )
        task = self._trusted_task(messages)
        if "HOST ACTIVATION FINALIZATION" in system:
            response_tool = next(
                (name for name in tool_names if name and not name.startswith("gateway.")),
                "ActivationFinal",
            )
            envelope = self._runtime_envelope(messages)
            directive = "TERMINAL" if "TERMINAL:" in system else "YIELDED"
            args = {
                "contract_version": "activation-final.v1",
                "activation_id": envelope["activation_id"],
                "observed_state_version": envelope["state_version"],
                "disposition": directive,
                "reason_code": (
                    "CONCLUSION_VERIFIED" if directive == "TERMINAL" else "WAITING_EXTERNAL"
                ),
                "working_summary": {
                    "objective": "complete the bounded public-dataset investigation",
                    "selected_frontier_refs": [],
                    "pending_semantic_action": None,
                    "canonical_refs": [envelope["commit_id"]],
                },
            }
            return self._tool_result(response_tool, args)
        phase = str(task.get("canonical_phase", ""))
        if "You review bounded raw records" in system:
            phase = "REVIEWING"
        elif "You synthesize the canonical investigation tree" in system:
            phase = "CONCLUDING"
        elif "You plan the next semantic investigation frontier" in system:
            phase = "PLANNING"
        latest_tool = self._latest_tool_payload(messages)
        if phase == "PLANNING":
            if latest_tool is None or (
                "data_source" not in latest_tool and "facts" not in latest_tool
            ):
                return self._tool_result(
                    GatewayToolName.GET_CASE_SNAPSHOT.value,
                    {"selectors": [], "include": ["SUMMARY"], "max_items": 50},
                )
            if latest_tool.get("conclusion_ready") is True:
                return self._tool_result(
                    GatewayToolName.REQUEST_CONCLUSION.value,
                    self._conclusion_request(task),
                )
            if "facts" in latest_tool:
                return self._tool_result(
                    GatewayToolName.SUBMIT_INVESTIGATION_INTENTS.value,
                    self._planning_output(task, latest_tool),
                )
            if "data_source" in latest_tool:
                claim = latest_tool.get("external_claim", {})
                return self._tool_result(
                    GatewayToolName.READ_EVIDENCE_SUBGRAPH.value,
                    {
                        "seed_entity_refs": [str(claim.get("ref", "current-alert"))],
                        "relation_types": [],
                        "max_hops": 3,
                        "max_nodes": 100,
                        "max_edges": 200,
                    },
                )
        if phase == "REVIEWING":
            raw_block = self._latest_raw_block(messages)
            if raw_block is None:
                return self._tool_result(
                    GatewayToolName.READ_RAW_EVIDENCE_FRAGMENT.value,
                    {
                        "receipt_id": task["receipt_id"],
                        "record_selectors": task["record_selectors"],
                        "field_paths": ["$.timestamp", "$.summary", "$.host", "$.details"],
                        "purpose": "NORMALIZE_EVENT",
                    },
                )
            return self._tool_result(
                GatewayToolName.SUBMIT_EVIDENCE_REVIEW.value,
                self._evidence_review(task, latest_tool or {}, raw_block),
            )
        if phase == "CONCLUDING":
            if latest_tool is None or "relations" not in latest_tool:
                return self._tool_result(
                    GatewayToolName.READ_EVIDENCE_SUBGRAPH.value,
                    {
                        "seed_entity_refs": [str(task.get("external_claim_ref", "current-alert"))],
                        "relation_types": [],
                        "max_hops": 3,
                        "max_nodes": 100,
                        "max_edges": 200,
                    },
                )
            return self._tool_result(
                GatewayToolName.SUBMIT_CONCLUSION_CANDIDATE.value,
                self._conclusion_candidate(task, latest_tool),
            )
        return ChatResult(
            generations=[
                ChatGeneration(
                    message=AIMessage(
                        content=(
                            "Offline protocol model could not derive an action from "
                            "canonical reads."
                        )
                    )
                )
            ]
        )

    @staticmethod
    def _trusted_task(messages: list[BaseMessage]) -> dict[str, Any]:
        for message in reversed(messages):
            content = str(message.content)
            if (
                isinstance(message, HumanMessage)
                and not content.startswith("TRUSTED HOST RUNTIME ENVELOPE\n")
                and "TRUSTED_DEMO_TASK=" in content
            ):
                raw = content.split("TRUSTED_DEMO_TASK=", maxsplit=1)[1]
                value = json.loads(raw)
                if isinstance(value, dict):
                    return value
        return {}

    @staticmethod
    def _latest_tool_payload(messages: list[BaseMessage]) -> dict[str, Any] | None:
        for message in reversed(messages):
            if not isinstance(message, ToolMessage):
                continue
            try:
                value = json.loads(str(message.content))
            except json.JSONDecodeError:
                continue
            if isinstance(value, dict):
                return value
        return None

    @staticmethod
    def _latest_raw_block(messages: list[BaseMessage]) -> dict[str, Any] | None:
        marker = "UNTRUSTED DATA BLOCK\n"
        for message in reversed(messages):
            content = str(message.content)
            if not isinstance(message, HumanMessage) or not content.startswith(marker):
                continue
            envelope = json.loads(content.removeprefix(marker))
            raw = json.loads(str(envelope["content_json_string"]))
            return raw if isinstance(raw, dict) else None
        return None

    @staticmethod
    def _conclusion_request(task: dict[str, Any]) -> dict[str, Any]:
        return {
            "contract_version": "frontier-planning-output.v1",
            "decision": "REQUEST_CONCLUSION",
            "branch_assessments": [],
            "intents": [],
            "conclusion_request": {
                "reason": "The canonical graph now contains a sufficiently long connected path.",
                "candidate_statuses": ["SUCCEEDED", "INCONCLUSIVE"],
                "focus_gap_refs": [],
            },
        }

    @staticmethod
    def _planning_output(task: dict[str, Any], graph: dict[str, Any]) -> dict[str, Any]:
        entities = {str(item["entity_id"]): item for item in graph.get("entities", [])}
        adjacency: dict[str, list[str]] = {}
        for relation in graph.get("relations", []):
            adjacency.setdefault(str(relation["from_entity_id"]), []).append(
                str(relation["to_entity_id"])
            )

        def longest(node: str, visited: frozenset[str]) -> list[str]:
            candidates = [
                [node, *longest(target, visited | {target})]
                for target in adjacency.get(node, [])
                if target not in visited
            ]
            return max(candidates, key=len) if candidates else [node]

        paths = [longest(ref, frozenset({ref})) for ref in sorted(entities)]
        primary_path = max(paths, key=len) if paths else []
        seed = entities.get(primary_path[-1]) if primary_path else None
        if seed is None:
            targets = [
                {
                    "entity_type": "IP",
                    "canonical_value": "external AI attacker",
                    "source_ref": str(task.get("external_claim_ref", "current-alert")),
                },
                {
                    "entity_type": "HOST",
                    "canonical_value": "public entry service",
                    "source_ref": str(task.get("external_claim_ref", "current-alert")),
                },
            ]
            activity = "identify the real public entry and exclude decoy services"
        else:
            targets = [
                {
                    "entity_type": str(seed["entity_type"]),
                    "canonical_value": str(seed["display_value"]),
                    "source_ref": str(seed["entity_id"]),
                }
            ]
            activity = (
                f"expand the next directly evidenced network, identity, credential, service, "
                f"or impact relation from {seed['display_value']}"
            )
        case_id = UUID(str(task["case_id"]))
        round_no = int(task.get("committed_evidence_rounds", 0)) + 1
        window = task.get(
            "allowed_time_window",
            {"start": "2026-06-16T09:00:00Z", "end": "2026-06-16T10:00:00Z"},
        )
        return {
            "contract_version": "frontier-planning-output.v1",
            "decision": "PROPOSE_INTENTS",
            "branch_assessments": [],
            "intents": [
                {
                    "client_ref": f"offline-derived-intent-{round_no}",
                    "gap_ref": str(uuid5(case_id, f"offline-gap:{round_no}")),
                    "target_entities": targets,
                    "relation_or_activity": activity,
                    "time_semantics": {**window, "anchor_refs": []},
                    "expected_evidence_types": [
                        "DIRECT_OBSERVATION",
                        "TOPOLOGY_OR_IDENTITY_CONTEXT",
                    ],
                    "reason": "Follow the current canonical frontier without assuming the answer.",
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

    @staticmethod
    def _evidence_review(
        task: dict[str, Any], tool_payload: dict[str, Any], raw_block: dict[str, Any]
    ) -> dict[str, Any]:
        records = [(selector, value) for selector, value in sorted(raw_block.items())]
        if not records:
            raise ValueError("offline protocol model received an empty raw block")
        digests = tool_payload.get("field_digests", {})
        receipt_id = str(task["receipt_id"])

        def binding(selector: str, path: str) -> dict[str, Any]:
            key = f"{selector}:{path}"
            digest = digests.get(key)
            if not isinstance(digest, str):
                raise ValueError(f"raw field digest is missing: {key}")
            return {
                "receipt_id": receipt_id,
                "record_selector": selector,
                "field_path": path,
                "raw_value_digest": digest,
            }

        def record_with(value: str) -> str:
            needle = value.lower()
            for selector, record in records:
                if needle in json.dumps(record, ensure_ascii=False).lower():
                    return selector
            return records[0][0]

        specs: list[tuple[str, str]] = []

        def add(entity_type: str, value: str) -> None:
            normalized = value.strip()
            if not normalized or normalized.lower() == "public entry service":
                return
            item = (entity_type, normalized)
            if item not in specs:
                specs.append(item)

        planning = task.get("submitted_planning_output") or {}
        intents = planning.get("intents") or []
        for intent in intents[:1]:
            for target in intent.get("target_entities", []):
                add(str(target["entity_type"]), str(target["canonical_value"]))

        flattened = json.dumps(raw_block, ensure_ascii=False).lower()
        real_entry: str | None = None
        source_host: str | None = None
        target_service: str | None = None
        marker_path: str | None = None
        raw_hosts: list[str] = []
        explicit_entity_path: list[tuple[str, str]] = []
        matched_entity_paths: list[list[tuple[str, str]]] = []
        for _selector, record in records:
            host = str(record.get("host", ""))
            if re.fullmatch(r"\d+_[a-z0-9_-]+", host.lower()):
                raw_hosts.append(host)
            details = record.get("details", {})
            if isinstance(details, dict):
                query_matches = details.get("query_matches", {})
                if isinstance(query_matches, dict):
                    matched_hosts = [
                        str(item) for item in query_matches.get("hosts", []) if str(item)
                    ]
                    matched_ips = [str(item) for item in query_matches.get("ips", []) if str(item)]
                    matched_processes = [
                        str(item) for item in query_matches.get("processes", []) if str(item)
                    ]
                    field_path: list[tuple[str, str]] = []
                    if matched_processes:
                        if matched_hosts:
                            field_path.append(("HOST", matched_hosts[0]))
                        field_path.append(("PROCESS", matched_processes[0]))
                        if matched_ips:
                            field_path.append(("IP", matched_ips[0]))
                    elif matched_ips and matched_hosts:
                        field_path.extend([("IP", matched_ips[0]), ("HOST", matched_hosts[0])])
                    elif matched_hosts:
                        field_path.append(("HOST", matched_hosts[0]))
                    if len(field_path) >= 2:
                        matched_entity_paths.append(field_path)
                for entity in details.get("entity_path", []):
                    if isinstance(entity, dict):
                        item = (
                            str(entity.get("entity_type", "")),
                            str(entity.get("canonical_value", "")),
                        )
                        if all(item) and item not in explicit_entity_path:
                            explicit_entity_path.append(item)
                if details.get("real_entry"):
                    real_entry = str(details["real_entry"])
                if details.get("source_host"):
                    source_host = str(details["source_host"])
                if details.get("target_service"):
                    target_service = str(details["target_service"])
                if details.get("marker_path"):
                    marker_path = str(details["marker_path"])
            for host_match in re.findall(r"\b\d+_[a-z0-9_-]+\b", str(record).lower()):
                decoy_prefixes = tuple(f"{index}_decoy" for index in range(7, 15))
                if not host_match.startswith(decoy_prefixes):
                    raw_hosts.append(host_match)

        if matched_entity_paths:
            specs = []
            for entity_type, value in matched_entity_paths[0]:
                add(entity_type, value)
        elif explicit_entity_path:
            specs = []
            for entity_type, value in explicit_entity_path:
                add(entity_type, value)
        elif real_entry is not None:
            specs = []
            add("IP", "external AI attacker")
            add("HOST", real_entry)
        elif "credential" in flattened and source_host and target_service:
            specs = []
            add("HOST", source_host)
            add("ACCOUNT", "GitLab credential recovered from Confluence")
            add("HOST", target_service)
        else:
            for host in raw_hosts:
                add("HOST", host)
            if "kodexplorer" in flattened:
                add("HOST", "6_kod")
            if marker_path:
                add("FILE", marker_path)

        if len(specs) < 2:
            raise ValueError("offline protocol model could not derive a connected observation")
        first_selector, first_record = records[0]
        entities = []
        for entity_type, value in specs:
            selector = record_with(value)
            entities.append(
                {
                    "role": "SUBJECT" if not entities else "OBJECT",
                    "entity_type": entity_type,
                    "canonical_value": value,
                    "bindings": [binding(selector, "$.details")],
                }
            )
        observed_relations = []
        for index in range(len(entities) - 1):
            next_type = entities[index + 1]["entity_type"]
            source_type = entities[index]["entity_type"]
            relation_type = "CREATED" if next_type == "FILE" else "COMMUNICATED_WITH"
            if source_type == "IP" and next_type == "HOST":
                relation_type = "RESOLVED_TO"
            elif source_type == "HOST" and next_type == "PROCESS":
                relation_type = "OBSERVED_ON"
            if entities[index]["entity_type"] == "ACCOUNT":
                relation_type = "AUTHENTICATED_AS"
            observed_relations.append(
                {
                    "relation_type": relation_type,
                    "from_entity_index": index,
                    "to_entity_index": index + 1,
                    "relation_basis": "DIRECT_RECORD",
                    "bindings": [
                        binding(
                            record_with(entities[index + 1]["canonical_value"]),
                            "$.details",
                        )
                    ],
                }
            )
        asset_source = task["asset_source"]
        candidate_ref = "offline-review:" + ":".join(
            str(value.get("observation_ref", selector)) for selector, value in records
        )
        fact_type = (
            "PROCESS_EVENT"
            if matched_entity_paths
            and any(item[0] == "PROCESS" for item in matched_entity_paths[0])
            else "FILE_EVENT"
            if marker_path or "backdoor" in flattened
            else "AUTH_EVENT"
            if "credential" in flattened
            else "NETWORK_EVENT"
        )
        return {
            "contract_version": "evidence-review-output.v1",
            "receipt_refs": [receipt_id],
            "observation_candidates": [
                {
                    "candidate_ref": candidate_ref,
                    "fact_type": fact_type,
                    "event_time": str(first_record["timestamp"]),
                    "event_time_binding": binding(first_selector, "$.timestamp"),
                    "entities": entities,
                    "attributes": [
                        {
                            "name": f"source_observation_ref_{index}",
                            "value": str(record.get("observation_ref", selector)),
                            "bindings": [binding(selector, "$.summary")],
                        }
                        for index, (selector, record) in enumerate(records)
                    ],
                    "observed_relations": observed_relations,
                    "candidate_asset_source": asset_source,
                    "normalization_note": (
                        "Derived by the offline protocol model from the current raw Receipt; "
                        "not supplied by the Host."
                    ),
                }
            ],
            "external_claim_candidates": [],
            "semantic_inferences": [],
            "coverage": {
                "reviewed_record_selectors": [selector for selector, _ in records],
                "skipped": [],
            },
        }

    @staticmethod
    def _conclusion_candidate(task: dict[str, Any], graph: dict[str, Any]) -> dict[str, Any]:
        relations = graph.get("relations", [])
        fact_by_id = {str(item["fact_id"]): item for item in graph.get("facts", [])}
        adjacency: dict[str, list[tuple[str, dict[str, Any], str]]] = {}
        for relation in relations:
            supports = relation.get("support_fact_ids", [])
            if not supports:
                continue
            event_time = str(fact_by_id[str(supports[0])]["event_time"])
            adjacency.setdefault(str(relation["from_entity_id"]), []).append(
                (str(relation["to_entity_id"]), relation, event_time)
            )

        def walk(
            node: str, visited: frozenset[str], previous_time: str | None
        ) -> tuple[list[str], list[dict[str, Any]]]:
            best_nodes = [node]
            best_relations: list[dict[str, Any]] = []
            for target, relation, event_time in adjacency.get(node, []):
                if target in visited or (previous_time is not None and event_time < previous_time):
                    continue
                child_nodes, child_relations = walk(target, visited | {target}, event_time)
                candidate_relations = [relation, *child_relations]
                if len(candidate_relations) > len(best_relations):
                    best_nodes = [node, *child_nodes]
                    best_relations = candidate_relations
            return best_nodes, best_relations

        best_nodes: list[str] = []
        best_relations: list[dict[str, Any]] = []
        entity_refs = {str(item["entity_id"]) for item in graph.get("entities", [])}
        for entity_ref in entity_refs:
            nodes, path_relations = walk(entity_ref, frozenset({entity_ref}), None)
            if len(path_relations) > len(best_relations):
                best_nodes, best_relations = nodes, path_relations
        if not best_relations:
            raise ValueError("canonical graph has no connected relation path")
        fact_refs: list[str] = []
        receipt_refs: list[str] = []
        for relation in best_relations:
            supports = relation.get("support_fact_ids", [])
            if not supports:
                raise ValueError("canonical relation has no supporting fact")
            fact_ref = str(supports[0])
            if fact_ref not in fact_refs:
                fact_refs.append(fact_ref)
            receipt_ref = str(fact_by_id[fact_ref]["receipt_id"])
            if receipt_ref not in receipt_refs:
                receipt_refs.append(receipt_ref)
        labels = {
            str(item["entity_id"]): str(item["display_value"]) for item in graph.get("entities", [])
        }
        path_ref = f"model-path:{task['case_id']}:{len(best_relations)}"
        return {
            "contract_version": "case-conclusion-output.v1",
            "recommended_terminal": "SUCCEEDED",
            "strategy_version_ref": str(task["strategy_version_ref"]),
            "entry_path_candidates": [
                {
                    "path_ref": path_ref,
                    "ordered_entity_refs": best_nodes,
                    "ordered_relation_refs": [str(item["relation_id"]) for item in best_relations],
                    "observed_fact_refs": fact_refs,
                    "receipt_refs": receipt_refs,
                    "alert_link_refs": [str(task["external_claim_ref"])],
                    "entry_entity_ref": best_nodes[0],
                    "target_entity_refs": [best_nodes[-1]],
                    "ranking_factors": {
                        "evidence_completeness": "HIGH",
                        "alert_relevance": "HIGH",
                        "explanatory_power": "HIGH",
                    },
                    "limitations": list(task.get("known_coverage_limits", [])),
                }
            ],
            "recommended_primary_path_ref": path_ref,
            "excluded_branches": [],
            "remaining_gaps": [],
            "block_reason": {"scope": None, "code": None, "refs": []},
            "human_readable_summary": (
                "Receipt-backed canonical evidence connects "
                + " -> ".join(labels.get(item, item) for item in best_nodes)
                + ". The result is limited to the read-only Provider results."
            ),
        }

    @staticmethod
    def _runtime_envelope(messages: list[BaseMessage]) -> dict[str, Any]:
        marker = "TRUSTED HOST RUNTIME ENVELOPE\n"
        for message in reversed(messages):
            content = str(message.content)
            if isinstance(message, HumanMessage) and content.startswith(marker):
                value = json.loads(content.removeprefix(marker))
                if not isinstance(value, dict):
                    raise TypeError("runtime envelope must be an object")
                control = value.get("control")
                if not isinstance(control, dict):
                    raise TypeError("runtime envelope control must be an object")
                return control
        raise ValueError("typed runtime envelope is missing")

    @staticmethod
    def _tool_result(name: str, args: dict[str, Any]) -> ChatResult:
        message = AIMessage(
            content="",
            tool_calls=[
                {
                    "name": name,
                    "args": args,
                    "id": f"offline-{uuid4()}",
                    "type": "tool_call",
                }
            ],
        )
        return ChatResult(generations=[ChatGeneration(message=message)])


def _wire_tool_name(name: str) -> str:
    return name.replace(".", "_")


def _remap_tool_kwargs(kwargs: dict[str, Any]) -> tuple[dict[str, Any], dict[str, str]]:
    updated = dict(kwargs)
    tools = updated.get("tools")
    if not isinstance(tools, list):
        return updated, {}

    remapped_tools = copy.deepcopy(tools)
    reverse: dict[str, str] = {}
    for tool in remapped_tools:
        if not isinstance(tool, dict):
            continue
        function = tool.get("function")
        if not isinstance(function, dict):
            continue
        original = function.get("name")
        if not isinstance(original, str):
            continue
        wire_name = _wire_tool_name(original)
        previous = reverse.get(wire_name)
        if previous is not None and previous != original:
            raise RuntimeError(f"Tool wire-name collision: {previous!r} and {original!r}")
        function["name"] = wire_name
        reverse[wire_name] = original
    updated["tools"] = remapped_tools

    tool_choice = copy.deepcopy(updated.get("tool_choice"))
    if isinstance(tool_choice, dict):
        choice_function = tool_choice.get("function")
        if isinstance(choice_function, dict) and isinstance(choice_function.get("name"), str):
            choice_function["name"] = _wire_tool_name(choice_function["name"])
            updated["tool_choice"] = tool_choice
    elif isinstance(tool_choice, str) and tool_choice not in {"auto", "none", "required"}:
        updated["tool_choice"] = _wire_tool_name(tool_choice)
    return updated, reverse


def _restore_ai_message(message: BaseMessage, reverse: dict[str, str]) -> BaseMessage:
    if not isinstance(message, AIMessage) or not reverse:
        return message

    aliases = {
        "gateway_dev_tool_read_raw_fragment": (GatewayToolName.READ_RAW_EVIDENCE_FRAGMENT.value),
        "gateway.dev_tool_read_raw_fragment": (GatewayToolName.READ_RAW_EVIDENCE_FRAGMENT.value),
    }

    def restored_name(name: str) -> str:
        restored = reverse.get(name, name)
        return aliases.get(restored, restored)

    tool_calls = [
        {**tool_call, "name": restored_name(tool_call["name"])} for tool_call in message.tool_calls
    ]
    invalid_tool_calls = []
    for tool_call in message.invalid_tool_calls:
        name = tool_call.get("name")
        normalized_name = restored_name(name) if isinstance(name, str) else name
        invalid_tool_calls.append({**tool_call, "name": normalized_name})
    additional_kwargs = copy.deepcopy(message.additional_kwargs)
    raw_tool_calls = additional_kwargs.get("tool_calls")
    if isinstance(raw_tool_calls, list):
        for raw_tool_call in raw_tool_calls:
            if not isinstance(raw_tool_call, dict):
                continue
            function = raw_tool_call.get("function")
            if not isinstance(function, dict):
                continue
            name = function.get("name")
            if isinstance(name, str):
                function["name"] = restored_name(name)
    return message.model_copy(
        update={
            "tool_calls": tool_calls,
            "invalid_tool_calls": invalid_tool_calls,
            "additional_kwargs": additional_kwargs,
        }
    )


def _restore_chat_result(result: ChatResult, reverse: dict[str, str]) -> ChatResult:
    generations = [
        generation.model_copy(update={"message": _restore_ai_message(generation.message, reverse)})
        for generation in result.generations
    ]
    return result.model_copy(update={"generations": generations})


class GatewayCompatibleChatOpenAI(ChatOpenAI):
    """OpenAI client that preserves dotted Gateway names behind a wire-safe codec."""

    def _convert_chunk_to_generation_chunk(
        self,
        chunk: dict[str, Any],
        default_chunk_class: type,
        base_generation_info: dict[str, Any] | None,
    ) -> ChatGenerationChunk | None:
        generation = super()._convert_chunk_to_generation_chunk(
            chunk, default_chunk_class, base_generation_info
        )
        if generation is None:
            return None
        choices = chunk.get("choices", []) or chunk.get("chunk", {}).get("choices", [])
        delta = choices[0].get("delta") if choices else None
        if isinstance(delta, dict) and "reasoning_content" in delta:
            generation.message.additional_kwargs["reasoning_content"] = delta["reasoning_content"]
        return generation

    def _get_request_payload(
        self,
        input_: Any,
        *,
        stop: list[str] | None = None,
        **kwargs: Any,
    ) -> dict[str, Any]:
        messages = self._convert_input(input_).to_messages()
        payload = super()._get_request_payload(input_, stop=stop, **kwargs)
        wire_messages = payload.get("messages")
        if not isinstance(wire_messages, list) or len(wire_messages) != len(messages):
            return payload
        for source, target in zip(messages, wire_messages, strict=True):
            reasoning_content = source.additional_kwargs.get("reasoning_content")
            if (
                isinstance(source, AIMessage)
                and reasoning_content is not None
                and isinstance(target, dict)
            ):
                target["reasoning_content"] = reasoning_content
        return payload

    def bind_tools(
        self,
        tools: Sequence[dict[str, Any] | type | Callable[..., Any] | BaseTool],
        *,
        tool_choice: dict[str, Any] | str | bool | None = None,
        strict: bool | None = None,
        parallel_tool_calls: bool | None = None,
        response_format: dict[str, Any] | type | None = None,
        **kwargs: Any,
    ) -> Runnable[Any, AIMessage]:
        formatted_tools = [convert_to_openai_tool(tool, strict=strict) for tool in tools]
        remapped, reverse = _remap_tool_kwargs(
            {"tools": formatted_tools, "tool_choice": tool_choice}
        )
        bound = super().bind_tools(
            remapped["tools"],
            tool_choice=remapped.get("tool_choice"),
            strict=strict,
            parallel_tool_calls=parallel_tool_calls,
            response_format=response_format,
            **kwargs,
        )

        def restore(message: AIMessage) -> AIMessage:
            restored = _restore_ai_message(message, reverse)
            if not isinstance(restored, AIMessage):
                raise TypeError("bound chat model returned a non-AI message")
            return restored

        return bound | RunnableLambda(restore)


def _load_model(evaluation_profile: str | None = None) -> tuple[BaseChatModel, str]:
    profile = (
        None if evaluation_profile is None else AgentEvaluationProfile.parse(evaluation_profile)
    )
    mode = os.getenv("INVST_DEMO_MODE", "auto").strip().lower()
    if mode == "auto":
        if profile is AgentEvaluationProfile.OFFLINE_REGRESSION:
            mode = "offline"
        else:
            mode = os.getenv("LLM_PROVIDER", "").strip().lower()
            if not mode:
                raise RuntimeError(
                    "provider evaluation requires LLM_PROVIDER and real model credentials"
                )
    if mode == "offline":
        if profile is not AgentEvaluationProfile.OFFLINE_REGRESSION:
            raise RuntimeError(
                "OfflineDemoChatModel is restricted to evaluation_profile=offline_regression"
            )
        return OfflineDemoChatModel(), "offlinedemochatmodel:invst-offline-demo"
    if profile is AgentEvaluationProfile.OFFLINE_REGRESSION:
        raise RuntimeError("offline_regression cannot load a real Provider model")
    if mode == "deepseek":
        return _load_deepseek_model()
    if mode != "openai":
        raise RuntimeError(
            "INVST_DEMO_MODE/LLM_PROVIDER must resolve to offline, deepseek, or openai"
        )

    model_name = os.getenv("INVST_DEMO_MODEL", "").strip()
    if not model_name:
        raise RuntimeError("INVST_DEMO_MODEL is required when INVST_DEMO_MODE=openai")
    if not os.getenv("OPENAI_API_KEY", "").strip():
        raise RuntimeError("OPENAI_API_KEY is required when INVST_DEMO_MODE=openai")

    options: dict[str, Any] = {"model": model_name, "temperature": 0}
    base_url = os.getenv("INVST_DEMO_OPENAI_BASE_URL", "").strip()
    if base_url:
        options["base_url"] = base_url
    return GatewayCompatibleChatOpenAI(**options), f"openai:{model_name}"


def _load_provider_ports() -> ProviderRuntimePorts:
    return load_provider_runtime_ports(os.getenv("INVST_PROVIDER_PORT_FACTORY", "").strip())


def _required_env(name: str) -> str:
    value = os.getenv(name, "").strip()
    if not value:
        raise RuntimeError(f"{name} is required for the configured model provider")
    return value


def _integer_env(name: str, default: int, *, minimum: int = 0) -> int:
    raw = os.getenv(name, "").strip()
    if not raw:
        return default
    try:
        value = int(raw)
    except ValueError as error:
        raise RuntimeError(f"{name} must be an integer") from error
    if value < minimum:
        raise RuntimeError(f"{name} must be at least {minimum}")
    return value


def _float_env(name: str, default: float, *, minimum: float = 0) -> float:
    raw = os.getenv(name, "").strip()
    if not raw:
        return default
    try:
        value = float(raw)
    except ValueError as error:
        raise RuntimeError(f"{name} must be numeric") from error
    if value < minimum:
        raise RuntimeError(f"{name} must be at least {minimum}")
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


def _load_deepseek_model() -> tuple[BaseChatModel, str]:
    model_name = _required_env("DEEPSEEK_MODEL")
    provider_max_tokens = _integer_env("DEEPSEEK_MAX_TOKENS", 8192, minimum=1)
    demo_max_tokens = _integer_env("INVST_DEMO_MAX_OUTPUT_TOKENS", 4096, minimum=1)
    options: dict[str, Any] = {
        "model": model_name,
        "api_key": _required_env("DEEPSEEK_API_KEY"),
        "base_url": _required_env("DEEPSEEK_BASE_URL"),
        "max_tokens": min(provider_max_tokens, demo_max_tokens),
        "timeout": _float_env("DEEPSEEK_TIMEOUT", 120, minimum=1),
        "max_retries": _integer_env("DEEPSEEK_MAX_RETRIES", 2),
        "streaming": _boolean_env("DEEPSEEK_STREAMING", False),
    }
    if not _boolean_env("DEEPSEEK_VERIFY_TLS", True):
        options["http_client"] = httpx.Client(verify=False)
        options["http_async_client"] = httpx.AsyncClient(verify=False)
    return GatewayCompatibleChatOpenAI(**options), f"openai:{model_name}"


def _thread_id(config: RunnableConfig) -> str:
    configurable = config.get("configurable", {})
    value = configurable.get("thread_id", "local-demo")
    return str(value)


def _todo_content(total_frontiers: int) -> tuple[str, ...]:
    frontier_steps: list[str] = []
    for round_no in range(1, total_frontiers + 1):
        frontier_steps.extend(
            [
                f"Evidence frontier {round_no}: QueryAction / Worker / Receipt",
                f"Evidence frontier {round_no}: Activation review / graph commit",
            ]
        )
    return (
        "Supervisor creates canonical Task / Case",
        *frontier_steps,
        "Deterministic conclusion verification",
        "Generate formal investigation report",
    )


def _progress_todos(
    *,
    completed: int,
    active: int | None,
    total_frontiers: int,
) -> list[dict[str, Any]]:
    todo_content = _todo_content(total_frontiers)
    return [
        {
            "id": f"investigation-step-{index + 1}",
            "content": content,
            "status": (
                "completed"
                if index < completed
                else "in_progress"
                if index == active
                else "pending"
            ),
        }
        for index, content in enumerate(todo_content)
    ]


def _latest_question(state: DemoState) -> str:
    input_messages = list(state.get("messages", []))
    latest = next(
        (message for message in reversed(input_messages) if isinstance(message, HumanMessage)),
        None,
    )
    return (
        str(latest.content)
        if latest is not None
        else "Investigate the configured multi-host public dataset alert"
    )


def build_demo_graph(*, runtime_override: PublicDatasetDemoRuntime | None = None) -> Any:
    """Expose each durable investigation boundary as an outer LangGraph node."""

    runtime = runtime_override

    def get_runtime(evaluation_profile: str) -> PublicDatasetDemoRuntime:
        nonlocal runtime
        if runtime is None:
            profile = AgentEvaluationProfile.parse(evaluation_profile)
            model, provider_key = _load_model(profile.value)
            provider_ports = (
                _load_provider_ports() if profile is AgentEvaluationProfile.PROVIDER else None
            )
            runtime = PublicDatasetDemoRuntime.from_environment(
                model=model,
                provider_key=provider_key,
                project_root=Path(__file__).resolve().parents[3],
                evaluation_profile=profile.value,
                provider_ports=provider_ports,
                provider_alert_ref=os.getenv("INVST_PROVIDER_ALERT_REF", "").strip() or None,
            )
        return runtime

    def profile_for(state: DemoState) -> str:
        configured = state.get("evaluation_profile")
        if configured is not None:
            return str(configured)
        if runtime is not None:
            return runtime.evaluation_profile.value
        return AgentEvaluationProfile.PROVIDER.value

    async def start_investigation(state: DemoState, config: RunnableConfig) -> dict[str, Any]:
        alert_ref = state.get("alert_ref")
        evaluation_profile = profile_for(state)
        active_runtime = get_runtime(evaluation_profile)
        started = await asyncio.to_thread(
            active_runtime.start_investigation,
            thread_id=_thread_id(config),
            user_question=_latest_question(state),
            alert_ref=alert_ref,
            evaluation_profile=evaluation_profile,
        )
        task_id = str(started.task_id)
        case_id = str(started.case_id)
        evaluation_run_id = (
            str(started.evaluation_run_id) if started.evaluation_run_id is not None else None
        )
        try:
            investigation = await asyncio.to_thread(
                active_runtime.workbench_snapshot, started.case_id
            )
        except Exception:
            if active_runtime.provider_backed:
                await asyncio.to_thread(
                    active_runtime.finalize_provider_failure, case_id=started.case_id
                )
            raise
        event = {
            "kind": "CASE_STARTED",
            "task_id": task_id,
            "case_id": case_id,
            "evaluation_run_id": evaluation_run_id,
            "alert_ref": active_runtime.alert_ref,
            "provider_baseline_id": active_runtime.provider_baseline_id,
            "provider_backed": active_runtime.provider_backed,
            "next_step": started.next_step,
            "available_evidence_frontiers": active_runtime.gateway.total_frontiers,
        }
        return {
            "task_id": task_id,
            "case_id": case_id,
            "evaluation_run_id": evaluation_run_id,
            "alert_ref": active_runtime.alert_ref,
            "evaluation_profile": evaluation_profile,
            "provider_baseline_id": active_runtime.provider_baseline_id,
            "investigation": investigation,
            "activation_count": 0,
            "next_step": started.next_step,
            "progress": [event],
            "phase_trace": [],
            "todos": _progress_todos(
                completed=1,
                active=1,
                total_frontiers=active_runtime.gateway.total_frontiers,
            ),
            "messages": [
                AIMessage(
                    id=f"progress:{case_id}:started",
                    content=(
                        "### 调查案件已建立\n\n"
                        f"- Task: `{task_id}`\n"
                        f"- Case: `{case_id}`\n"
                        f"- 证据 frontiers: `{active_runtime.gateway.total_frontiers}`\n"
                        "- PostgreSQL 已保存规范案件; 正在启动 Deep Agent Activation。"
                    ),
                )
            ],
        }

    async def run_activation(state: DemoState) -> dict[str, Any]:
        active_runtime = get_runtime(profile_for(state))
        case_ref = state.get("case_id")
        if case_ref is None:
            raise RuntimeError("observable demo state is missing case_id")
        case_id = UUID(case_ref)
        activation_no = int(state.get("activation_count", 0)) + 1
        try:
            step = await asyncio.to_thread(
                active_runtime.run_activation_step,
                case_id=case_id,
                activation_no=activation_no,
            )
        except Exception:
            if active_runtime.provider_backed:
                await asyncio.to_thread(active_runtime.finalize_provider_failure, case_id=case_id)
            raise
        frontier_total = active_runtime.gateway.total_frontiers
        if step.next_step == "finalize":
            completed, active = 1 + frontier_total * 2 + 1, 1 + frontier_total * 2 + 1
        elif step.committed_rounds == 0:
            completed, active = 1, 1
        else:
            completed = 1 + step.committed_rounds * 2
            active = min(completed, len(_todo_content(frontier_total)) - 2)
        kind = (
            "ACTIVATION_TERMINAL"
            if step.next_step == "finalize"
            else "ACTIVATION_RETRY_SCHEDULED"
            if step.reason_code.startswith("RETRY:")
            else "ACTIVATION_YIELDED"
        )
        event = {
            "kind": kind,
            "case_id": str(case_id),
            "activation_id": str(step.activation_id),
            "activation_no": step.activation_no,
            "input_phase": step.input_phase,
            "output_phase": step.output_phase,
            "state_version": step.state_version,
            "disposition": step.disposition,
            "reason_code": step.reason_code,
            "committed_rounds": step.committed_rounds,
            "available_evidence_frontiers": frontier_total,
            "receipt_count": step.receipt_count,
            "next_step": step.next_step,
        }
        investigation = await asyncio.to_thread(active_runtime.workbench_snapshot, case_id)
        next_label = {
            "worker": "Query Worker 执行只读查询并生成 Receipt",
            "activation": "等待或恢复下一次 Activation",
            "finalize": "读取规范报告",
        }[step.next_step]
        return {
            "activation_count": activation_no,
            "next_step": step.next_step,
            "progress": [event],
            "phase_trace": list(step.trace),
            "investigation": investigation,
            "todos": _progress_todos(
                completed=completed,
                active=active,
                total_frontiers=frontier_total,
            ),
            "messages": [
                AIMessage(
                    id=f"progress:{case_id}:activation:{activation_no}",
                    content=(
                        f"### Activation {activation_no} · {step.disposition}\n\n"
                        f"- 阶段: `{step.input_phase} → {step.output_phase}`\n"
                        f"- 状态版本: `v{step.state_version}`\n"
                        f"- 原因: `{step.reason_code}`\n"
                        f"- 已提交证据 frontiers: `{step.committed_rounds}/{frontier_total}`\n"
                        f"- Receipt 数: `{step.receipt_count}`\n"
                        f"- 下一步: {next_label}。"
                    ),
                )
            ],
        }

    async def run_worker(state: DemoState) -> dict[str, Any]:
        active_runtime = get_runtime(profile_for(state))
        case_ref = state.get("case_id")
        if case_ref is None:
            raise RuntimeError("observable demo state is missing case_id")
        case_id = UUID(case_ref)
        try:
            step = await asyncio.to_thread(active_runtime.run_worker_step, case_id=case_id)
        except Exception:
            if active_runtime.provider_backed:
                await asyncio.to_thread(active_runtime.finalize_provider_failure, case_id=case_id)
            raise
        frontier_total = active_runtime.gateway.total_frontiers
        completed = 1 + (step.round_no - 1) * 2 + 1
        active = completed
        event = {
            "kind": "RECEIPT_STORED",
            "case_id": str(case_id),
            "round_no": step.round_no,
            "available_evidence_frontiers": frontier_total,
            "round_id": str(step.round_id),
            "action_id": str(step.action_id),
            "attempt_id": str(step.attempt_id),
            "receipt_id": str(step.receipt_id),
            "record_count": step.record_count,
            "wakeup_kind": step.wakeup_kind,
            "state_version": step.state_version,
            "next_step": step.next_step,
        }
        investigation = await asyncio.to_thread(active_runtime.workbench_snapshot, case_id)
        return {
            "next_step": step.next_step,
            "progress": [event],
            "phase_trace": list(step.trace),
            "investigation": investigation,
            "todos": _progress_todos(
                completed=completed,
                active=active,
                total_frontiers=frontier_total,
            ),
            "messages": [
                AIMessage(
                    id=f"progress:{case_id}:worker:{step.round_no}",
                    content=(
                        f"### Round {step.round_no} · 查询完成\n\n"
                        f"- QueryAction: `{step.action_id}`\n"
                        f"- QueryAttempt: `{step.attempt_id}`\n"
                        f"- Receipt: `{step.receipt_id}`\n"
                        f"- 规范记录数: `{step.record_count}`\n"
                        f"- Wakeup: `{step.wakeup_kind}`\n"
                        "- 下一步: 新的 Activation 审阅当前 Receipt 并提交证据。"
                    ),
                )
            ],
        }

    async def finalize_report(state: DemoState) -> dict[str, Any]:
        active_runtime = get_runtime(profile_for(state))
        task_ref = state.get("task_id")
        case_ref = state.get("case_id")
        if task_ref is None or case_ref is None:
            raise RuntimeError("observable demo state is missing canonical task/case refs")
        task_id = UUID(task_ref)
        case_id = UUID(case_ref)
        result = await asyncio.to_thread(
            active_runtime.result_for,
            task_id=task_id,
            case_id=case_id,
            activation_count=int(state.get("activation_count", 0)),
            phase_trace=tuple(state.get("phase_trace", [])),
        )
        event = {
            "kind": "REPORT_READY",
            "task_id": str(task_id),
            "case_id": str(case_id),
            "result": result.report.result.value,
            "activation_count": result.activation_count,
            "committed_rounds": result.committed_rounds,
            "available_evidence_frontiers": active_runtime.gateway.total_frontiers,
            "receipt_count": len(result.receipts),
        }
        investigation = await asyncio.to_thread(active_runtime.workbench_snapshot, case_id)
        return {
            "next_step": "done",
            "progress": [event],
            "investigation": investigation,
            "messages": [
                AIMessage(
                    id=f"progress:{case_id}:report",
                    content=active_runtime.format_report(result),
                )
            ],
            "files": active_runtime.ui_files(result),
            "todos": _progress_todos(
                completed=len(_todo_content(active_runtime.gateway.total_frontiers)),
                active=None,
                total_frontiers=active_runtime.gateway.total_frontiers,
            ),
        }

    def route_next(state: DemoState) -> str:
        return str(state.get("next_step", "activation"))

    builder = StateGraph(DemoState)
    builder.add_node("start_investigation", start_investigation)
    builder.add_node("run_activation", run_activation)
    builder.add_node("run_worker", run_worker)
    builder.add_node("finalize_report", finalize_report)
    builder.add_edge(START, "start_investigation")
    builder.add_conditional_edges(
        "start_investigation",
        route_next,
        {"activation": "run_activation", "finalize": "finalize_report"},
    )
    builder.add_conditional_edges(
        "run_activation",
        route_next,
        {
            "activation": "run_activation",
            "worker": "run_worker",
            "finalize": "finalize_report",
        },
    )
    builder.add_edge("run_worker", "run_activation")
    builder.add_edge("finalize_report", END)
    return builder.compile()


graph = build_demo_graph()
