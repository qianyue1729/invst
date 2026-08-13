"""Thin DEDALE composition adapters preserve autonomous multi-query budgets."""

from pathlib import Path
from uuid import uuid4

from invst.application.ids import canonical_digest
from invst.contracts.compiler import (
    CompilerAssetRef,
    IntentCompilerRequest,
    ParentIntentFeedback,
)
from invst.contracts.enums import AssetMode
from invst.contracts.skills.planning import InvestigationIntent
from invst.providers.dedale.provider import DedaleProvider, DedaleProviderSettings
from invst.providers.dedale.wiring import (
    DedaleIntentCompilerAdapter,
    FrozenDedaleQueryAdapter,
)


def test_compiled_plan_reserves_one_scan_slice_not_the_whole_case(
    dedale_root: Path,
) -> None:
    settings = DedaleProviderSettings(
        dataset_version="fixture-v1",
        catalog_version="fixture-catalog-v1",
        alert_source="suricata_alerts",
        alert_window_start="2025-01-10T09:59:00Z",
        alert_window_end="2025-01-10T10:01:00Z",
        allowed_time_start="2025-01-10T09:55:00Z",
        allowed_time_end="2025-01-10T10:10:00Z",
        max_calls=1,
        max_rows=100_000,
        max_bytes=256 * 1024 * 1024,
        max_cost_units=32,
        max_results=50,
    )
    provider = DedaleProvider(dedale_root, settings=settings)
    catalog = provider.read_catalog()
    descriptor = catalog.alerts[0]
    ip_entity = next(item for item in descriptor.initial_entities if item.entity_type.value == "IP")
    intent_ref = uuid4()
    result = DedaleIntentCompilerAdapter(provider, settings=settings).compile(
        IntentCompilerRequest(
            case_id=uuid4(),
            round_id=uuid4(),
            intent_ref=intent_ref,
            intent=InvestigationIntent.model_validate(
                {
                    "client_ref": "intent:test-scan-slice",
                    "gap_ref": str(uuid4()),
                    "target_entities": [ip_entity.model_dump(mode="json")],
                    "relation_or_activity": "process activity",
                    "time_semantics": {
                        "start": descriptor.allowed_time_range.start,
                        "end": descriptor.allowed_time_range.end,
                    },
                    "expected_evidence_types": ["process event"],
                    "reason": "Inspect endpoint activity related to the alert host",
                    "priority": 1,
                    "narrowing_claim": {
                        "narrowed_dimensions": [],
                        "unchanged_dimensions": [],
                    },
                }
            ),
            parent_intent_and_feedback=ParentIntentFeedback(),
            asset_ref=CompilerAssetRef(mode=AssetMode.APPROVED, version_or_digest="asset-v1"),
            capability_snapshot_ref=catalog.baseline.capability_snapshot_ref,
            connection_constraint_ref=catalog.baseline.content_digest,
            budget_view_ref="budget:test",
        )
    )

    assert result.frozen_query_plan is not None, (
        result.refinement_feedback.feedback.violations
        if result.refinement_feedback is not None
        else None
    )
    usage = result.frozen_query_plan.estimated_usage
    assert usage.rows == 25_000 < settings.max_rows
    assert usage.bytes == 64 * 1024 * 1024 < settings.max_bytes
    assert usage.cost_units == 8 < settings.max_cost_units


def test_unknown_refinement_parent_returns_typed_feedback(
    provider: DedaleProvider,
    provider_settings: DedaleProviderSettings,
) -> None:
    catalog = provider.read_catalog()
    descriptor = catalog.alerts[0]
    parent_ref = uuid4()
    intent_ref = uuid4()
    ip_entity = next(item for item in descriptor.initial_entities if item.entity_type.value == "IP")

    result = DedaleIntentCompilerAdapter(provider, settings=provider_settings).compile(
        IntentCompilerRequest(
            case_id=uuid4(),
            round_id=uuid4(),
            intent_ref=intent_ref,
            intent=InvestigationIntent.model_validate(
                {
                    "client_ref": "intent:stale-parent",
                    "gap_ref": str(uuid4()),
                    "target_entities": [ip_entity.model_dump(mode="json")],
                    "relation_or_activity": "dns activity",
                    "time_semantics": {
                        "start": descriptor.allowed_time_range.start,
                        "end": descriptor.allowed_time_range.end,
                    },
                    "expected_evidence_types": ["dns event"],
                    "reason": "Narrow a prior DNS query without assuming its availability.",
                    "priority": 1,
                    "narrowing_parent_intent_ref": str(parent_ref),
                    "narrowing_claim": {
                        "narrowed_dimensions": ["TIME"],
                        "unchanged_dimensions": ["ENTITIES", "FIELDS", "RESULT_SCALE"],
                    },
                }
            ),
            parent_intent_and_feedback=ParentIntentFeedback(intent_ref=parent_ref),
            asset_ref=CompilerAssetRef(mode=AssetMode.APPROVED, version_or_digest="asset-v1"),
            capability_snapshot_ref=catalog.baseline.capability_snapshot_ref,
            connection_constraint_ref=catalog.baseline.content_digest,
            budget_view_ref="budget:test-stale-parent",
        )
    )

    assert result.frozen_query_plan is None
    assert result.refinement_feedback is not None
    assert result.refinement_feedback.feedback.code == "UNCOMPILABLE"


def test_network_intent_fans_out_authorized_sources_and_keeps_bounded_records(
    dedale_root: Path,
) -> None:
    settings = DedaleProviderSettings(
        dataset_version="fixture-v1",
        catalog_version="fixture-catalog-v1",
        alert_source="suricata_alerts",
        alert_window_start="2025-01-10T09:59:00Z",
        alert_window_end="2025-01-10T10:01:00Z",
        allowed_time_start="2025-01-10T09:55:00Z",
        allowed_time_end="2025-01-10T10:10:00Z",
        max_calls=4,
        max_rows=100_000,
        max_bytes=256 * 1024 * 1024,
        max_cost_units=32,
        max_results=50,
    )
    provider = DedaleProvider(dedale_root, settings=settings)
    catalog = provider.read_catalog()
    descriptor = catalog.alerts[0]
    network_ip_entity = next(
        item for item in descriptor.initial_entities if item.entity_type.value == "IP"
    )
    compiled = DedaleIntentCompilerAdapter(provider, settings=settings).compile(
        IntentCompilerRequest(
            case_id=uuid4(),
            round_id=uuid4(),
            intent_ref=uuid4(),
            intent=InvestigationIntent.model_validate(
                {
                    "client_ref": "intent:test-network-fanout",
                    "gap_ref": str(uuid4()),
                    "target_entities": [network_ip_entity.model_dump(mode="json")],
                    "relation_or_activity": "network activity",
                    "time_semantics": {
                        "start": descriptor.allowed_time_range.start,
                        "end": descriptor.allowed_time_range.end,
                    },
                    "expected_evidence_types": ["network event"],
                    "reason": "Correlate network and endpoint evidence across authorized sources",
                    "priority": 1,
                    "narrowing_claim": {
                        "narrowed_dimensions": [],
                        "unchanged_dimensions": [],
                    },
                }
            ),
            parent_intent_and_feedback=ParentIntentFeedback(),
            asset_ref=CompilerAssetRef(mode=AssetMode.APPROVED, version_or_digest="asset-v1"),
            capability_snapshot_ref=catalog.baseline.capability_snapshot_ref,
            connection_constraint_ref=catalog.baseline.content_digest,
            budget_view_ref="budget:test",
        )
    )

    assert compiled.frozen_query_plan is not None
    source_values = compiled.frozen_query_plan.arguments["sources"]
    assert isinstance(source_values, list)
    sources = set(map(str, source_values))
    assert {"suricata_alerts", "system_endpoint_events"} <= sources
    plan_payload = compiled.frozen_query_plan.model_dump(mode="json", exclude={"plan_digest"})
    plan_payload["arguments"] = {"sources": sorted(sources)}
    plan_payload["plan_digest"] = canonical_digest(plan_payload)
    unfiltered_plan = compiled.frozen_query_plan.__class__.model_validate(plan_payload)
    result = FrozenDedaleQueryAdapter(provider).execute(unfiltered_plan.model_dump(mode="json"))
    assert len(result.records) == 2
    assert {item["source"]["source"] for item in result.records} == {
        "suricata_alerts",
        "system_endpoint_events",
    }
