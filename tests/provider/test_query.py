from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any

import pytest

from invst.application.ids import canonical_digest
from invst.contracts import FrozenProviderQueryPlan
from invst.providers.dedale import DedaleProvider


def _replacement_plan(
    plan: FrozenProviderQueryPlan, **changes: Any
) -> FrozenProviderQueryPlan:
    payload = plan.model_dump(mode="json")
    payload.pop("plan_digest")
    payload.update(changes)
    payload["plan_digest"] = canonical_digest(payload)
    return FrozenProviderQueryPlan.model_validate(payload)


def test_query_only_accepts_the_frozen_contract(
    provider: DedaleProvider,
    make_plan: Callable[..., FrozenProviderQueryPlan],
) -> None:
    plan = make_plan()

    with pytest.raises(TypeError, match="FrozenProviderQueryPlan"):
        provider.execute(plan.model_dump(mode="json"))  # type: ignore[arg-type]


def test_query_reads_real_gzip_jsonl_and_sanitizes_hidden_fields(
    provider: DedaleProvider,
    make_plan: Callable[..., FrozenProviderQueryPlan],
) -> None:
    result = provider.execute(make_plan())

    assert len(result.records) == 1
    record = result.records[0]
    assert record["host"] == "10.0.0.5"
    assert record["details"]["process"]["name"] == "ssh.exe"
    assert record["source"]["source"] == "system_endpoint_events"
    assert "archive_member" not in record["source"]
    assert result.scanned_rows == 1
    assert result.scanned_bytes is not None and result.scanned_bytes > 0
    serialized = json.dumps(record, ensure_ascii=False).casefold()
    for secret in (
        "hidden-hop",
        "ssh-secret",
        "scp-secret",
        "hidden-query-ref",
        "hiddenpath",
        "expectedobservationref",
    ):
        assert secret not in serialized


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"provider_baseline_ref": "provider:dedale:other"}, "baseline"),
        ({"alert_ref": "alert:dedale:other"}, "alert"),
        ({"alert_descriptor_digest": "b" * 64}, "descriptor"),
        ({"authorized_scope_digest": "c" * 64}, "scope digest"),
        ({"capability_ref": "dedale.admin"}, "capability"),
        ({"schema_fingerprint": "d" * 64}, "schema"),
        (
            {
                "read_only_proof": {
                    "declaration_ref": "capability:dedale.write",
                    "verdict": "VERIFIED",
                }
            },
            "read-only",
        ),
        (
            {
                "collection_scope": {
                    "entities": ["IP:10.0.0.5"],
                    "start": "2025-01-10T09:54:59Z",
                    "end": "2025-01-10T10:05:00Z",
                    "fields": ["timestamp", "host", "process", "source", "summary"],
                    "max_results": 5,
                }
            },
            "time",
        ),
        (
            {
                "collection_scope": {
                    "entities": ["IP:203.0.113.99"],
                    "start": "2025-01-10T09:59:00Z",
                    "end": "2025-01-10T10:05:00Z",
                    "fields": ["timestamp", "host", "process", "source", "summary"],
                    "max_results": 5,
                }
            },
            "entity",
        ),
        (
            {"arguments": {"sources": ["unapproved_source"], "hosts": ["10.0.0.5"]}},
            "source",
        ),
        (
            {
                "collection_scope": {
                    "entities": ["IP:10.0.0.5"],
                    "start": "2025-01-10T09:59:00Z",
                    "end": "2025-01-10T10:05:00Z",
                    "fields": ["timestamp", "host", "hidden_truth"],
                    "max_results": 5,
                }
            },
            "field",
        ),
        (
            {
                "collection_scope": {
                    "entities": ["IP:10.0.0.5"],
                    "start": "2025-01-10T09:59:00Z",
                    "end": "2025-01-10T10:05:00Z",
                    "fields": ["timestamp", "host", "process", "source", "summary"],
                    "max_results": 51,
                }
            },
            "result",
        ),
        (
            {
                "estimated_usage": {
                    "calls": 2,
                    "rows": 100,
                    "bytes": 1_048_576,
                    "cost_units": 1,
                }
            },
            "budget",
        ),
        (
            {
                "estimated_usage": {
                    "calls": 1,
                    "rows": 1_001,
                    "bytes": 1_048_576,
                    "cost_units": 1,
                }
            },
            "budget",
        ),
        (
            {
                "estimated_usage": {
                    "calls": 1,
                    "rows": 100,
                    "bytes": 1_048_577,
                    "cost_units": 1,
                }
            },
            "budget",
        ),
        (
            {
                "estimated_usage": {
                    "calls": 1,
                    "rows": 100,
                    "bytes": 1_048_576,
                    "cost_units": 5,
                }
            },
            "budget",
        ),
    ],
)
def test_query_rejects_authority_and_scope_expansion(
    provider: DedaleProvider,
    make_plan: Callable[..., FrozenProviderQueryPlan],
    change: dict[str, Any],
    message: str,
) -> None:
    plan = _replacement_plan(make_plan(), **change)

    with pytest.raises(PermissionError, match=message):
        provider.execute(plan)


def test_query_rejects_plan_digest_tampering(
    provider: DedaleProvider,
    make_plan: Callable[..., FrozenProviderQueryPlan],
) -> None:
    plan = make_plan().model_copy(update={"plan_digest": "f" * 64})

    with pytest.raises(PermissionError, match="plan digest"):
        provider.execute(plan)


def test_query_revalidates_copied_models_and_rejects_hidden_hints(
    provider: DedaleProvider,
    make_plan: Callable[..., FrozenProviderQueryPlan],
) -> None:
    plan = make_plan().model_copy(
        update={
            "arguments": {
                "sources": ["system_endpoint_events"],
                "expectedObservationRef": "dedale-raw:hidden-answer",
            }
        }
    )

    with pytest.raises(PermissionError, match="invalid frozen query contract"):
        provider.execute(plan)


def test_partition_manifest_cannot_escape_readonly_root(
    provider: DedaleProvider,
    make_plan: Callable[..., FrozenProviderQueryPlan],
    dedale_root: Any,
) -> None:
    manifest_path = dedale_root / "partitioned" / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    endpoint = next(
        item for item in manifest["partitions"] if item["source"] == "system_logs_labels"
    )
    endpoint["path"] = "../../outside.jsonl.gz"
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")

    with pytest.raises((PermissionError, ValueError), match=r"partition|scope|root"):
        provider.execute(make_plan())
