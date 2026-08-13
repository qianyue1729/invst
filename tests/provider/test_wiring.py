"""Thin DEDALE composition adapters preserve autonomous multi-query budgets."""

from pathlib import Path
from uuid import uuid4

from invst.contracts.compiler import (
    CompilerAssetRef,
    IntentCompilerRequest,
    ParentIntentFeedback,
)
from invst.contracts.enums import AssetMode
from invst.contracts.skills.planning import InvestigationIntent
from invst.providers.dedale.provider import DedaleProvider, DedaleProviderSettings
from invst.providers.dedale.wiring import DedaleIntentCompilerAdapter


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
                    "target_entities": [
                        descriptor.initial_entities[0].model_dump(mode="json")
                    ],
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
