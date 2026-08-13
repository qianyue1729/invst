from __future__ import annotations

import gzip
import json
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest

from invst.application.ids import canonical_digest
from invst.contracts import FrozenProviderQueryPlan
from invst.demo.dedale import DEDALE_FILES, DEDALE_SCENARIO_ID
from invst.providers.dedale import DedaleProvider, DedaleProviderSettings


def _write_partition(
    root: Path, *, source: str, host: str, records: list[dict[str, Any]]
) -> dict[str, Any]:
    relative = Path(
        f"source={source}/date=2025-01-10/host={host}/part-00000.jsonl.gz"
    )
    path = root / "partitioned" / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    with gzip.open(path, "wt", encoding="utf-8") as stream:
        for record in records:
            stream.write(json.dumps(record, ensure_ascii=False) + "\n")
    return {
        "path": relative.as_posix(),
        "source": source,
        "date": "2025-01-10",
        "host": host,
        "compressed_bytes": path.stat().st_size,
    }


@pytest.fixture
def dedale_root(tmp_path: Path) -> Path:
    root = tmp_path / DEDALE_SCENARIO_ID
    alert_record = {
        "timestamp": "2025-01-10T10:00:00Z",
        "host": "sensor-1",
        "event_id": "suricata-alert",
        "summary": (
            "Suspicious inbound connection from 10.0.0.5 to 10.0.0.8 "
            "requires investigation"
        ),
        "details": {
            "program": "suricata",
            "severity": 3,
            "severity_label": "Error",
            "source": {"ip": "10.0.0.5"},
            "destination": {"ip": "10.0.0.8"},
            "type": "network_alert",
            "groundTruth": {"expectedPath": "hidden-alert-path"},
            "expectedObservationRef": "dedale-raw:hidden-alert-ref",
            "ssh_answer": "hidden-ssh-answer",
            "scpAnswer": "hidden-scp-answer",
        },
        "source": {
            "dataset": DEDALE_SCENARIO_ID,
            "source": "suricata_alerts",
            "archive_member": "suricata_alerts.jsonl",
            "row": 7,
        },
        "layer": "ObservedFact",
    }
    endpoint_record = {
        "timestamp": "2025-01-10T10:02:00Z",
        "host": "10.0.0.5",
        "event_id": "process_start",
        "summary": "A remote client process was observed by endpoint telemetry",
        "details": {
            "process": {
                "name": "ssh.exe",
                "command_line": "ssh analyst@10.0.0.8",
            },
            "user": {"name": "analyst"},
            "destination": {"ip": "10.0.0.8"},
            "label": 2,
            "attack_step": "hidden-hop",
            "ssh_answer": "ssh-secret",
            "scpAnswer": "scp-secret",
            "nested": {
                "expectedObservationRef": "dedale-raw:hidden-query-ref",
                "hiddenPath": ["10.0.0.5", "10.0.0.8"],
            },
        },
        "source": {
            "dataset": DEDALE_SCENARIO_ID,
            "source": "system_logs_labels",
            "archive_member": (
                "system_labels/clients/malicious_events_class_1_and_2.jsonl"
            ),
            "row": 19,
        },
        "layer": "ObservedFact",
    }
    partitions = [
        _write_partition(
            root,
            source="suricata_alerts",
            host="sensor-1",
            records=[alert_record],
        ),
        _write_partition(
            root,
            source="system_logs_labels",
            host="10.0.0.5",
            records=[endpoint_record],
        ),
    ]
    rows_by_source = {item.source: 0 for item in DEDALE_FILES}
    rows_by_source["suricata_alerts"] = 1
    rows_by_source["system_logs_labels"] = 1
    manifest = {
        "contract_version": "dedale-partition-manifest.v1",
        "dataset_id": DEDALE_SCENARIO_ID,
        "partition_format": "gzip-jsonl",
        "partition_keys": ["source", "date", "host"],
        "created_at": datetime.now(UTC).isoformat(),
        "raw_files": [],
        "rows": 2,
        "rows_by_source": rows_by_source,
        "rows_by_member": {},
        "partition_count": len(partitions),
        "partitioned_bytes": sum(item["compressed_bytes"] for item in partitions),
        "partitions": partitions,
    }
    (root / "partitioned" / "manifest.json").write_text(
        json.dumps(manifest), encoding="utf-8"
    )
    return root


@pytest.fixture
def provider_settings() -> DedaleProviderSettings:
    return DedaleProviderSettings(
        dataset_version="fixture-v1",
        catalog_version="fixture-catalog-v1",
        alert_source="suricata_alerts",
        alert_window_start="2025-01-10T09:59:00Z",
        alert_window_end="2025-01-10T10:01:00Z",
        allowed_time_start="2025-01-10T09:55:00Z",
        allowed_time_end="2025-01-10T10:10:00Z",
        max_calls=1,
        max_rows=1_000,
        max_bytes=1_048_576,
        max_cost_units=4,
        max_results=50,
    )


@pytest.fixture
def provider(
    dedale_root: Path, provider_settings: DedaleProviderSettings
) -> DedaleProvider:
    return DedaleProvider(dedale_root, settings=provider_settings)


@pytest.fixture
def make_plan(
    provider: DedaleProvider,
) -> Callable[..., FrozenProviderQueryPlan]:
    def factory(**changes: Any) -> FrozenProviderQueryPlan:
        descriptor = provider.read_catalog().alerts[0]
        payload: dict[str, Any] = {
            "plan_id": UUID("00000000-0000-7000-8000-000000000001"),
            "intent_ref": UUID("00000000-0000-7000-8000-000000000002"),
            "intent_digest": "a" * 64,
            "provider_baseline_ref": provider.baseline.provider_baseline_ref,
            "alert_ref": descriptor.alert_ref,
            "alert_descriptor_digest": descriptor.descriptor_digest,
            "authorized_scope_digest": provider.authorized_scope_digest,
            "asset_ref": {"mode": "APPROVED", "version_or_digest": "asset-v1"},
            "capability_ref": provider.capability_ref,
            "schema_fingerprint": provider.schema_fingerprint,
            "read_only_proof": {
                "declaration_ref": provider.read_only_declaration_ref,
                "verdict": "VERIFIED",
            },
            "arguments": {
                "sources": ["system_endpoint_events"],
                "hosts": ["10.0.0.5"],
                "processes": ["ssh.exe"],
            },
            "collection_scope": {
                "entities": ["IP:10.0.0.5"],
                "start": "2025-01-10T09:59:00Z",
                "end": "2025-01-10T10:05:00Z",
                "fields": ["timestamp", "host", "process", "source", "summary"],
                "max_results": 5,
            },
            "expected_result_contract": {
                "record_paths": ["$[*]"],
                "schema_ref": provider.result_schema_ref,
            },
            "estimated_usage": {
                "calls": 1,
                "rows": 100,
                "bytes": 1_048_576,
                "cost_units": 1,
            },
            "compiler_version": "provider-compiler-v1",
        }
        payload.update(changes)
        payload["plan_digest"] = "0" * 64
        draft = FrozenProviderQueryPlan.model_validate(payload)
        digest = canonical_digest(
            draft.model_dump(mode="json", exclude={"plan_digest"})
        )
        return draft.model_copy(update={"plan_digest": digest})

    return factory
