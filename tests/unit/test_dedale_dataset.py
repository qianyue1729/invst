"""DEDALE preparation and bounded partition-scan contracts."""

from __future__ import annotations

import hashlib
import json
import zipfile
from dataclasses import replace
from pathlib import Path

from invst.demo import dedale
from invst.demo.dataset import PublicDatasetProjection
from invst.demo.multiround import PublicDatasetReadonlyProvider

PROJECT_ROOT = Path(__file__).resolve().parents[2]


def test_deployable_dataset_manifest_matches_pinned_runtime_files() -> None:
    descriptor = json.loads(
        (
            PROJECT_ROOT / "datasets" / dedale.DEDALE_SCENARIO_ID / "manifest.json"
        ).read_text(encoding="utf-8")
    )

    assert descriptor["scenario_id"] == dedale.DEDALE_SCENARIO_ID
    assert descriptor["deployment"]["raw_data_committed_to_git"] is False
    assert descriptor["storage"]["raw_compressed_bytes"] == sum(
        item.size for item in dedale.DEDALE_FILES
    )
    assert descriptor["files"] == [
        {
            "datafile_id": item.datafile_id,
            "name": item.name,
            "bytes": item.size,
            "md5": item.md5,
            "source": item.source,
        }
        for item in dedale.DEDALE_FILES
    ]


def _synthetic_archive(path: Path) -> dedale.DedaleFile:
    path.parent.mkdir(parents=True)
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as zipped:
        zipped.writestr(
            "events/sample.jsonl",
            "\n".join(
                json.dumps(
                    {
                        "@timestamp": f"2025-01-0{day}T10:00:00Z",
                        "host": {"name": f"host-{day}"},
                        "event": {
                            "code": day,
                            "action": "Process Create",
                            "type": ["process_start"],
                        },
                        "process": {
                            "name": "ssh.exe" if day == 1 else "other.exe",
                            "command_line": f"ssh alice@10.0.0.{day}",
                        },
                        "user": {"name": "alice" if day == 1 else "bob"},
                        "destination": {"ip": f"10.0.0.{day}", "port": 22},
                        "message": f"event {day}",
                        "label": 1,
                        "attack_step": "hidden-answer",
                    }
                )
                for day in (1, 2)
            ),
        )
    content = path.read_bytes()
    return dedale.DedaleFile(
        1,
        path.name,
        len(content),
        hashlib.md5(content, usedforsecurity=False).hexdigest(),
        "synthetic_source",
    )


def test_partition_conversion_and_scan_are_streamed_and_bounded(
    tmp_path: Path, monkeypatch
) -> None:
    root = tmp_path / "dedale"
    item = _synthetic_archive(root / "raw" / "synthetic.zip")
    monkeypatch.setattr(dedale, "DEDALE_FILES", (item,))

    manifest = dedale.partition_dedale_archives(root, part_bytes=1024)

    assert manifest["rows"] == 2
    assert manifest["rows_by_source"] == {"synthetic_source": 2}
    assert manifest["partition_count"] == 2
    scan = dedale.scan_dedale_partitions(
        root, sources=["synthetic_source"], max_compressed_bytes=0
    )
    assert scan["rows_scanned"] == 2
    assert scan["files_scanned"] == 2
    assert scan["compressed_bytes_scanned"] > 0
    assert scan["truncated"] is False

    field_query = dedale.DedaleFieldQuery(
        sources=("synthetic_source",),
        start="2025-01-01T09:59:00Z",
        end="2025-01-01T10:01:00Z",
        hosts=("host-1",),
        ips=("10.0.0.1",),
        processes=("ssh.exe",),
        usernames=("alice",),
        event_types=("process_start",),
        text_terms=("ssh",),
        partition_hosts=("host-1",),
        max_results=5,
    )
    records, metrics = dedale.query_dedale_partitions(root, field_query)
    assert len(records) == 1
    assert records[0]["observation_ref"].startswith("dedale-raw:")
    assert records[0]["details"]["query_matches"] == {
        "hosts": ["host-1"],
        "ips": ["10.0.0.1"],
        "processes": ["ssh.exe"],
        "usernames": ["alice"],
        "event_types": ["process_start"],
    }
    assert "label" not in records[0]["details"]
    assert "attack_step" not in records[0]["details"]
    assert metrics["rows_scanned"] == 1
    negative_filters = (
        {"start": "2025-01-01T10:01:01Z", "end": "2025-01-01T10:02:00Z"},
        {"hosts": ("different-host",), "partition_hosts": ()},
        {"ips": ("10.0.0.99",)},
        {"processes": ("different.exe",)},
        {"usernames": ("mallory",)},
        {"event_types": ("authentication_failure",)},
    )
    for replacement in negative_filters:
        unmatched, _ = dedale.query_dedale_partitions(
            root, replace(field_query, **replacement)
        )
        assert unmatched == []


def test_readonly_provider_performs_real_dedale_partition_scan(
    tmp_path: Path, monkeypatch
) -> None:
    root = tmp_path / "dedale"
    item = _synthetic_archive(root / "raw" / "synthetic.zip")
    monkeypatch.setattr(dedale, "DEDALE_FILES", (item,))
    dedale.partition_dedale_archives(root, part_bytes=1024)
    monkeypatch.setenv("INVST_DEDALE_SCAN_BYTES", "0")
    dataset = PublicDatasetProjection(
        provenance={
            "id": dedale.DEDALE_SCENARIO_ID,
            "partition_manifest": str(root / "partitioned" / "manifest.json"),
        },
        alert={},
        observations=(),
        nodes=(),
        edges=(),
        limitations=(),
        evidence_rounds=(
            {
                "round_no": 1,
                "observation_refs": [],
                "pressure_sources": ["synthetic_source"],
            },
        ),
        conclusion={},
        budget={},
    )

    result = PublicDatasetReadonlyProvider(dataset).execute(
        {
            "read_only_proof": {"verdict": "VERIFIED"},
            "arguments": {
                "case_id": "synthetic-case",
                "canonical_round": 1,
                "query_ref": "synthetic-query",
                "field_query": {
                    "sources": ["synthetic_source"],
                    "start": "2025-01-01T09:59:00Z",
                    "end": "2025-01-01T10:01:00Z",
                    "hosts": ["host-1"],
                    "ips": ["10.0.0.1"],
                    "processes": ["ssh.exe"],
                    "usernames": ["alice"],
                    "event_types": ["process_start"],
                    "max_results": 5,
                    "max_compressed_bytes": 0,
                },
            },
            "collection_scope": {
                "start": "2025-01-01T09:59:00Z",
                "end": "2025-01-01T10:01:00Z",
                "max_results": 5,
            },
        }
    )

    metrics = result.records[0]["details"]["query_execution"]
    assert result.records[0]["host"] == "host-1"
    assert metrics["rows_scanned"] == 1
    assert result.scanned_rows == 1
    assert result.scanned_bytes == metrics["compressed_bytes_scanned"]
