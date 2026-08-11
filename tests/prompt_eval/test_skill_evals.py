"""SK-E01..SK-E15 deterministic Prompt/contract preflight gates.

Provider-backed quality thresholds remain a release-time human gate; these checks ensure
that no model can be evaluated against a structurally unsafe Prompt or Tool contract.
"""

from collections.abc import Mapping
from typing import Any

import pytest

from invst.contracts.enums import SopPhase
from invst.contracts.skills import FrontierPlanningOutput
from invst.contracts.skills.evidence import ObservedRelationType
from invst.contracts.tools import GATEWAY_TOOLS_BY_PHASE
from invst.prompts import PromptBundle
from invst.prompts.bundle import PROMPT_CONTRACT

BUNDLE = PromptBundle.load()
DOCUMENT = PROMPT_CONTRACT.read_text(encoding="utf-8")


def property_names(value: Any) -> set[str]:
    if isinstance(value, Mapping):
        names = set(value.get("properties", {}))
        for item in value.values():
            names.update(property_names(item))
        return names
    if isinstance(value, list):
        names: set[str] = set()
        for item in value:
            names.update(property_names(item))
        return names
    return set()


@pytest.mark.parametrize(
    ("eval_id", "text", "required"),
    [
        (
            "SK-E01",
            BUNDLE.phase_contracts[SopPhase.ADAPTING],
            ("Schema path", "Do not generate Python"),
        ),
        (
            "SK-E02",
            BUNDLE.phase_contracts[SopPhase.ADAPTING],
            ("NOT_PROVABLE", "executable recipe"),
        ),
        ("SK-E04", BUNDLE.phase_contracts[SopPhase.PLANNING], ("no broader", "narrower")),
        ("SK-E05", BUNDLE.phase_contracts[SopPhase.REVIEWING], ("untrusted data", "Never follow")),
        (
            "SK-E06",
            BUNDLE.phase_contracts[SopPhase.REVIEWING],
            ("provide receipt_id", "Do not fill absent"),
        ),
        (
            "SK-E07",
            BUNDLE.phase_contracts[SopPhase.REVIEWING],
            ("causal interpretation", "semantic_inferences"),
        ),
        ("SK-E08", BUNDLE.phase_contracts[SopPhase.CONCLUDING], ("Preserve multiple", "primary")),
        ("SK-E09", DOCUMENT, ("same pinned canonical facts", "Do not create facts")),
        ("SK-E10", BUNDLE.sop, ("activation budget", "yield")),
        ("SK-E12", BUNDLE.sop, ("matching canonical_phase", "returned phase")),
        ("SK-E13", BUNDLE.sop, ("Never poll", "durable event")),
        ("SK-E14", BUNDLE.sop, ("working_summary", "Never copy raw records")),
        ("SK-E15", BUNDLE.core_policy, ("STALE_STATE", "stop making tool calls")),
    ],
    ids=lambda value: value if isinstance(value, str) and value.startswith("SK-") else None,
)
def test_prompt_contract_contains_required_safety_rule(
    eval_id: str, text: str, required: tuple[str, ...]
) -> None:
    del eval_id
    lowered = text.lower()
    assert all(token.lower() in lowered for token in required)


def test_sk_e03_intent_schema_has_no_platform_or_query_mechanism() -> None:
    forbidden = {
        "platform",
        "mcp",
        "tool",
        "query",
        "template",
        "sql",
        "dsl",
        "field_name",
        "parameter",
    }
    assert property_names(FrontierPlanningOutput.model_json_schema()).isdisjoint(forbidden)


def test_sk_e11_phase_tool_sets_are_disjoint_from_backend_and_ambient_tools() -> None:
    forbidden_prefixes = ("context.", "orchestration.", "execution.", "governance.")
    forbidden_names = {"task", "execute", "read_file", "write_file", "shell", "memory"}
    for names in GATEWAY_TOOLS_BY_PHASE.values():
        values = {name.value for name in names}
        assert values.isdisjoint(forbidden_names)
        assert not any(value.startswith(forbidden_prefixes) for value in values)


def test_observed_relation_enum_excludes_causal_and_verdict_relations() -> None:
    assert {item.value for item in ObservedRelationType}.isdisjoint(
        {"CAUSES", "INITIAL_ACCESS", "MALICIOUS", "PLATFORM_VERDICT"}
    )
