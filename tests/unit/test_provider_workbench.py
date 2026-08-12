"""Provider-backed Workbench contracts must not regress to curated round replay."""

import json

import pytest

from invst.demo.dataset import load_public_dataset
from invst.demo.multiround import PublicDatasetReadonlyProvider
from invst.demo.workbench_api import alert_catalog, runtime_profile


def _plan(*, term: str, excluded: list[str] | None = None) -> dict[str, object]:
    return {
        "read_only_proof": {"verdict": "VERIFIED"},
        "arguments": {
            "case_id": "case-provider-test",
            "canonical_round": 1,
            "exclude_observation_refs": excluded or [],
            "intent_query": {
                "client_ref": "intent-provider-test",
                "relation_or_activity": term,
                "target_entities": [{"canonical_value": term}],
                "expected_evidence_types": [term],
            },
        },
        "collection_scope": {
            "start": "2026-06-16T09:00:00+00:00",
            "end": "2026-06-16T10:00:00+00:00",
            "max_results": 5,
        },
    }


def test_provider_executes_intent_query_without_dataset_round_fallback() -> None:
    dataset = load_public_dataset()
    provider = PublicDatasetReadonlyProvider(dataset, provider_backed=True)

    matched = provider.execute(_plan(term="1_halo public entry"))
    assert matched.records
    assert any("1_halo" in json.dumps(item) for item in matched.records)
    assert all("real_entry" not in item["details"] for item in matched.records)

    unmatched = provider.execute(_plan(term="definitely_nonexistent_provider_term_xyz"))
    assert unmatched.records == []
    assert "dataset_round" not in provider.scan_history[-1]


def test_provider_query_honors_observation_exclusion() -> None:
    dataset = load_public_dataset()
    provider = PublicDatasetReadonlyProvider(dataset, provider_backed=True)
    first = provider.execute(_plan(term="1_halo"))
    first_refs = [str(item["observation_ref"]) for item in first.records]

    second = provider.execute(_plan(term="1_halo", excluded=first_refs))

    assert not set(first_refs).intersection(
        {str(item["observation_ref"]) for item in second.records}
    )


def test_workbench_catalog_exposes_scope_but_not_hidden_conclusion() -> None:
    descriptor = alert_catalog()["alerts"][0]

    assert descriptor["alert_ref"]
    assert descriptor["provider_baseline"]["provider_baseline_id"]
    assert descriptor["authorized_scope"]["read_only"] is True
    rendered = json.dumps(descriptor, ensure_ascii=False)
    assert '"conclusion"' not in rendered
    assert '"evidence_rounds"' not in rendered


def test_offline_runtime_profile_is_not_evaluation_enabled(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("INVST_DEMO_MODE", "offline")

    profile = runtime_profile()

    assert profile["provider_backed"] is False
    assert profile["evaluation_enabled"] is False
