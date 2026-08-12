"""Deterministic construction of immutable investigation-tree snapshots."""
from collections.abc import Mapping, Sequence
from copy import deepcopy
from typing import Any
from uuid import UUID, uuid5

from invst.contracts.persistence import InvestigationTreeDocument
from invst.contracts.tools import StartAlertTracingRequest


def initial_investigation_tree(
    case_id: UUID, request: StartAlertTracingRequest
) -> InvestigationTreeDocument:
    root_branch_ref = uuid5(case_id, "branch:root")
    initial_gap_ref = uuid5(case_id, "gap:initial-entry-path")
    return InvestigationTreeDocument.model_validate(
        {
            "contract_version": "investigation-tree.v1",
            "objective": request.user_reason,
            "initial_entity_refs": [
                f"{item.entity_type.value}:{item.canonical_value}"
                for item in request.initial_entities
            ],
            "external_claim_refs": [f"alert:{request.alert_external_ref}"],
            "root_branch_ref": root_branch_ref,
            "branches": [
                {
                    "branch_ref": root_branch_ref,
                    "label": "initial entry path",
                    "status": "ACTIVE",
                    "parent_branch_ref": None,
                    "gap_refs": [initial_gap_ref],
                    "hypothesis_refs": [],
                    "evidence_refs": [],
                    "reason": "Trace the alert to a receipt-backed initial entry path",
                }
            ],
            "gaps": [
                {
                    "gap_ref": initial_gap_ref,
                    "description": "Establish a complete initial entry path",
                    "status": "OPEN",
                    "source_refs": [f"alert:{request.alert_external_ref}"],
                }
            ],
            "hypotheses": [],
            "active_frontier_refs": [initial_gap_ref],
            "pruned_branch_refs": [],
            "completed_rounds": [],
            "conclusion_ready": False,
        }
    )


def commit_investigation_tree(
    previous: Mapping[str, Any],
    *,
    case_id: UUID,
    round_id: UUID,
    round_no: int,
    receipt_refs: Sequence[UUID],
    admitted_fact_refs: Sequence[UUID],
    planning_output: Mapping[str, Any] | None,
    evidence_review_output: Mapping[str, Any] | None,
    continue_investigation: bool,
) -> InvestigationTreeDocument:
    """Apply one round's semantic audit objects without granting them fact authority."""

    document = InvestigationTreeDocument.model_validate(previous).model_dump(mode="python")
    branches = {UUID(str(item["branch_ref"])): deepcopy(item) for item in document["branches"]}
    gaps = {UUID(str(item["gap_ref"])): deepcopy(item) for item in document["gaps"]}
    hypotheses = {
        UUID(str(item["hypothesis_ref"])): deepcopy(item) for item in document["hypotheses"]
    }
    root_ref = UUID(str(document["root_branch_ref"]))
    root = branches[root_ref]

    for assessment in (planning_output or {}).get("branch_assessments", []):
        branch_ref = UUID(str(assessment["branch_ref"]))
        branch = branches.get(branch_ref)
        if branch is None:
            continue
        status = str(assessment["status_suggestion"])
        branch["status"] = {
            "CONTINUE": "ACTIVE",
            "EXHAUSTED": "EXHAUSTED",
            "BLOCKED": "BLOCKED",
            "EXCLUDED": "EXCLUDED",
        }[status]
        branch["reason"] = str(assessment["reason"])
        if status == "EXCLUDED":
            document["pruned_branch_refs"] = list(
                dict.fromkeys([*document["pruned_branch_refs"], branch_ref])
            )

    planned_gap_refs: list[UUID] = []
    for intent in (planning_output or {}).get("intents", []):
        gap_ref = UUID(str(intent["gap_ref"]))
        planned_gap_refs.append(gap_ref)
        gaps[gap_ref] = {
            "gap_ref": gap_ref,
            "description": str(intent["reason"]),
            "status": "PLANNED",
            "source_refs": [
                str(entity["source_ref"]) for entity in intent.get("target_entities", [])
            ],
        }
        root["gap_refs"] = list(dict.fromkeys([*root["gap_refs"], gap_ref]))

    new_hypothesis_refs: list[UUID] = []
    for index, inference in enumerate(
        (evidence_review_output or {}).get("semantic_inferences", [])
    ):
        hypothesis_ref = uuid5(round_id, f"hypothesis:{index}")
        suggested_gap_ref = uuid5(round_id, f"hypothesis-gap:{index}")
        new_hypothesis_refs.append(hypothesis_ref)
        hypotheses[hypothesis_ref] = {
            "hypothesis_ref": hypothesis_ref,
            "statement": str(inference["statement"]),
            "status": "ACTIVE",
            "supporting_refs": [
                str(item["receipt_id"])
                for item in inference.get("supporting_raw_bindings", [])
            ],
            "suggested_gap_ref": suggested_gap_ref,
        }
        gaps[suggested_gap_ref] = {
            "gap_ref": suggested_gap_ref,
            "description": str(inference["suggested_gap"]),
            "status": "OPEN" if continue_investigation else "EXHAUSTED",
            "source_refs": [str(hypothesis_ref)],
        }
        root["gap_refs"] = list(dict.fromkeys([*root["gap_refs"], suggested_gap_ref]))

    for gap_ref in planned_gap_refs:
        gaps[gap_ref]["status"] = "FILLED" if admitted_fact_refs else "EXHAUSTED"
    root["hypothesis_refs"] = list(
        dict.fromkeys([*root["hypothesis_refs"], *new_hypothesis_refs])
    )
    root["evidence_refs"] = list(
        dict.fromkeys([*root["evidence_refs"], *(str(item) for item in admitted_fact_refs)])
    )
    root["status"] = "ACTIVE" if continue_investigation else "COMPLETE"
    root["reason"] = (
        "Evidence committed; continue with remaining frontiers"
        if continue_investigation
        else "Evidence committed; tree is ready for conclusion selection"
    )
    branches[root_ref] = root

    document["branches"] = list(branches.values())
    document["gaps"] = list(gaps.values())
    document["hypotheses"] = list(hypotheses.values())
    document["active_frontier_refs"] = [
        gap_ref for gap_ref, gap in gaps.items() if gap["status"] in {"OPEN", "PLANNED"}
    ]
    document["completed_rounds"] = [
        *document["completed_rounds"],
        {
            "round_id": round_id,
            "round_no": round_no,
            "receipt_refs": list(receipt_refs),
            "admitted_fact_refs": list(admitted_fact_refs),
        },
    ]
    document["conclusion_ready"] = not continue_investigation
    return InvestigationTreeDocument.model_validate(document)
