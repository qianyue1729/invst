"""Deterministic projection tests for the pinned public investigation dataset."""

from pathlib import Path

from invst.demo.dataset import (
    SYSMON_RECORD_IDS,
    SYSTEM_RECORD_IDS,
    _build_graph,
    _build_observations,
    try_load_public_dataset,
)


def _sysmon_records() -> dict[str, dict[str, object]]:
    return {
        record_id: {
            "record_id": record_id,
            "line": int(record_id),
            "event_id": "1",
            "timestamp": f"2020-12-09 11:21:{index:02d}",
            "computer": "win-dc-533.attackrange.local",
            "data": {
                "Image": "C:\\Windows\\System32\\sc.exe",
                "CommandLine": (
                    'sc create "Example Service" binpath= '
                    '"C:\\Program Files\\windows_service.exe"'
                ),
                "User": "ATTACKRANGE\\Administrator",
                "ParentImage": "C:\\Windows\\System32\\cmd.exe",
                "TargetFilename": "C:\\Program Files\\windows_service.exe",
                "CreationUtcTime": "2020-12-09 11:21:53.837",
                "TargetObject": "HKLM\\System\\CurrentControlSet\\Services\\Example Service",
                "Details": "C:\\Program Files\\windows_service.exe",
                "IntegrityLevel": "System",
                "Hashes": "SHA256=F37F",
                "EventType": "DeleteKey",
            },
        }
        for index, record_id in enumerate(sorted(SYSMON_RECORD_IDS))
    }


def _system_records() -> dict[str, dict[str, object]]:
    return {
        record_id: {
            "record_id": record_id,
            "line": int(record_id),
            "source_timestamp": "12/09/2020 11:21:53 AM",
            "ComputerName": "win-dc-533.attackrange.local",
            "EventCode": "7045" if record_id == "84021" else "7036",
            "Service Name": "Example Service",
            "Service File Name": "C:\\Program Files\\windows_service.exe",
            "Service Type": "user mode service",
            "Service Start Type": "auto start",
            "Service Account": "LocalSystem",
            "Message": "Example Service state changed",
        }
        for record_id in SYSTEM_RECORD_IDS
    }


def test_projection_keeps_observed_facts_bound_to_public_records() -> None:
    observations = _build_observations(_sysmon_records(), _system_records())  # type: ignore[arg-type]
    nodes, edges = _build_graph()

    assert len(observations) == 10
    assert {item["layer"] for item in observations} == {"ObservedFact"}
    assert all(item["source"]["commit"] for item in observations)
    assert all(item["source"]["file_sha256"] for item in observations)
    fact_refs = {item["ref"] for item in observations}
    supported_refs = {
        ref for edge in edges for ref in edge.get("supported_by", [])
    }
    assert supported_refs <= fact_refs
    assert {node["ref"] for node in nodes} >= {
        "service:example",
        "process:program-3612",
        "technique:T1574.009",
    }


def test_missing_dataset_fails_closed_without_network(tmp_path: Path) -> None:
    assert try_load_public_dataset(tmp_path) is None
