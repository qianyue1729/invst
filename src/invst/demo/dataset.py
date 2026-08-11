"""Pinned open-source attack dataset projection for the local investigation demo."""

import hashlib
import json
import os
import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parents[3]
DATASET_ID = "splunk-first-time-windows-service"
DATASET_REPOSITORY = "https://github.com/splunk/attack_data"
DATASET_COMMIT = "4145e8b60fd8a3d44bc2170d1eb343fe7247387b"
DATASET_PAGE = "https://research.splunk.com/attack_data/cc9b2672-efc9-11eb-926b-550bf0943fbb/"
DEFAULT_DATASET_ROOT = PROJECT_ROOT / ".demo" / "datasets" / DATASET_ID


@dataclass(frozen=True, slots=True)
class DatasetFile:
    name: str
    sha256: str
    size: int
    record_format: str


DATASET_FILES = (
    DatasetFile(
        "windows-powershell.log",
        "c5ae1eceeab52982cce614fadaed33fae80ad18c9042985cc844b229734e6f92",
        23_169_613,
        "splunk-key-value",
    ),
    DatasetFile(
        "windows-security.log",
        "f3d433e62217d332d5b640cc8c11bf5ae6cb39d6ac97207e129464bca0db5a8e",
        6_110_765,
        "splunk-key-value",
    ),
    DatasetFile(
        "windows-sysmon.log",
        "169810177257faf0dad0c5ff3a11bd439d412fc8026956588f25f9baddd1d306",
        18_754_333,
        "windows-event-xml-lines",
    ),
    DatasetFile(
        "windows-system.log",
        "56133cf80e8f10379fb401599752699aee138ccf56716ee178d96918e6e05210",
        391_936,
        "splunk-key-value",
    ),
    DatasetFile(
        "dataset.yml",
        "aac38499a61952caa9dc16f06ed779874cf1937b950f45928ec1ae9819f1f14b",
        1_060,
        "metadata",
    ),
    DatasetFile(
        "LICENSE",
        "8505946b2464fa90223996d99eecbc7639a86648ca071f0cac21695be2623a0a",
        11_344,
        "license",
    ),
)

TIMESTAMP_LINE = re.compile(r"^\d{2}/\d{2}/\d{4} \d{2}:\d{2}:\d{2} [AP]M$")
SYSMON_RECORD_IDS = frozenset({"8385", "8399", "8401", "8417", "8420", "8433", "8716"})
SYSTEM_RECORD_IDS = frozenset({"84021", "84022", "84023"})


class DemoDatasetError(RuntimeError):
    """The local public dataset is missing, corrupt, or incompatible."""


@dataclass(frozen=True, slots=True)
class PublicDatasetProjection:
    provenance: dict[str, Any]
    alert: dict[str, Any]
    observations: tuple[dict[str, Any], ...]
    nodes: tuple[dict[str, Any], ...]
    edges: tuple[dict[str, Any], ...]
    limitations: tuple[str, ...]

    def snapshot(self, *, max_items: int = 50) -> dict[str, Any]:
        return {
            "dataset": self.provenance,
            "external_claim": self.alert,
            "investigation_question": (
                "Reconstruct the service creation and execution chain, identify the demonstrated "
                "ATT&CK behavior, and state what cannot be concluded from this telemetry."
            ),
            "observed_facts": list(self.observations[:max_items]),
            "canonical_refs": [node["ref"] for node in self.nodes[:max_items]],
            "known_coverage_limits": list(self.limitations),
        }

    def subgraph(self, *, max_nodes: int = 100, max_edges: int = 200) -> dict[str, Any]:
        return {
            "nodes": list(self.nodes[:max_nodes]),
            "edges": list(self.edges[:max_edges]),
            "observed_facts": list(self.observations),
            "known_coverage_limits": list(self.limitations),
        }

    def ui_files(self) -> dict[str, str]:
        provenance_lines = [
            "# Open-source dataset provenance",
            "",
            f"- Dataset: {self.provenance['title']}",
            f"- Repository: {self.provenance['repository']}",
            f"- Pinned commit: `{self.provenance['commit']}`",
            f"- License: {self.provenance['license']}",
            f"- Dataset page: {self.provenance['dataset_page']}",
            "",
            "The UI receives only deterministic normalized evidence summaries. The downloaded raw "
            "logs remain in the ignored `.demo/datasets` directory and are never exposed as model "
            "filesystem access.",
        ]
        evidence = {
            "external_claim": self.alert,
            "observed_facts": self.observations,
            "limitations": self.limitations,
        }
        graph = {"nodes": self.nodes, "edges": self.edges}
        return {
            "/dataset/PROVENANCE.md": "\n".join(provenance_lines),
            "/investigation/evidence-summary.json": json.dumps(
                evidence, ensure_ascii=False, indent=2
            ),
            "/investigation/evidence-graph.json": json.dumps(
                graph, ensure_ascii=False, indent=2
            ),
        }


def dataset_root() -> Path:
    configured = os.getenv("INVST_DEMO_DATASET_ROOT", "").strip()
    return Path(configured).resolve() if configured else DEFAULT_DATASET_ROOT


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def verify_dataset(root: Path) -> tuple[dict[str, Any], ...]:
    verified: list[dict[str, Any]] = []
    for item in DATASET_FILES:
        path = root / item.name
        if not path.is_file():
            raise DemoDatasetError(
                f"dataset file is missing: {item.name}; run scripts/setup-demo-dataset.ps1"
            )
        size = path.stat().st_size
        if size != item.size:
            raise DemoDatasetError(f"dataset size mismatch for {item.name}")
        if _sha256_file(path) != item.sha256:
            raise DemoDatasetError(f"dataset digest mismatch for {item.name}")
        verified.append(
            {
                "name": item.name,
                "bytes": item.size,
                "sha256": item.sha256,
                "format": item.record_format,
            }
        )
    return tuple(verified)


def _count_records(path: Path, *, xml_lines: bool = False) -> int:
    count = 0
    with path.open("r", encoding="utf-8", errors="replace") as stream:
        for line in stream:
            stripped = line.rstrip("\r\n")
            if (xml_lines and stripped.startswith("<Event ")) or (
                not xml_lines and TIMESTAMP_LINE.fullmatch(stripped)
            ):
                count += 1
    return count


def _xml_text(root: ET.Element, tag: str) -> str:
    element = root.find(f".//{{*}}{tag}")
    return element.text.strip() if element is not None and element.text else ""


def _read_sysmon_records(path: Path) -> dict[str, dict[str, Any]]:
    records: dict[str, dict[str, Any]] = {}
    with path.open("r", encoding="utf-8", errors="strict") as stream:
        for line_number, line in enumerate(stream, start=1):
            if not any(
                f"<EventRecordID>{record_id}</EventRecordID>" in line
                for record_id in SYSMON_RECORD_IDS
            ):
                continue
            root = ET.fromstring(line)
            record_id = _xml_text(root, "EventRecordID")
            data = {
                element.attrib.get("Name", ""): element.text or ""
                for element in root.findall(".//{*}EventData/{*}Data")
            }
            records[record_id] = {
                "record_id": record_id,
                "line": line_number,
                "event_id": _xml_text(root, "EventID"),
                "timestamp": data.get("UtcTime") or _xml_text(root, "TimeCreated"),
                "computer": _xml_text(root, "Computer"),
                "data": data,
            }
    missing = SYSMON_RECORD_IDS - records.keys()
    if missing:
        raise DemoDatasetError(f"required Sysmon records are missing: {sorted(missing)}")
    return records


def _parse_text_record(lines: list[str]) -> dict[str, Any]:
    fields: dict[str, str] = {"source_timestamp": lines[0]}
    for line in lines[1:]:
        if "=" in line:
            key, value = line.split("=", 1)
            fields[key.strip()] = value.strip()
        elif ":" in line:
            key, value = line.split(":", 1)
            fields[key.strip()] = value.strip()
    return fields


def _read_system_records(path: Path) -> dict[str, dict[str, Any]]:
    records: dict[str, dict[str, Any]] = {}
    current: list[str] = []
    start_line = 0

    def store(lines: list[str], line_number: int) -> None:
        if not lines:
            return
        fields = _parse_text_record(lines)
        record_id = fields.get("RecordNumber", "")
        if record_id in SYSTEM_RECORD_IDS:
            records[record_id] = {"record_id": record_id, "line": line_number, **fields}

    with path.open("r", encoding="utf-8", errors="replace") as stream:
        for line_number, line in enumerate(stream, start=1):
            stripped = line.rstrip("\r\n")
            if TIMESTAMP_LINE.fullmatch(stripped):
                store(current, start_line)
                current = [stripped]
                start_line = line_number
            elif current:
                current.append(stripped)
    store(current, start_line)
    missing = SYSTEM_RECORD_IDS - records.keys()
    if missing:
        raise DemoDatasetError(f"required System records are missing: {sorted(missing)}")
    return records


def _source(file_name: str, record: dict[str, Any], *field_paths: str) -> dict[str, Any]:
    file_item = next(item for item in DATASET_FILES if item.name == file_name)
    return {
        "repository": DATASET_REPOSITORY,
        "commit": DATASET_COMMIT,
        "file": file_name,
        "file_sha256": file_item.sha256,
        "record_selector": f"EventRecordID={record['record_id']}",
        "source_line": record["line"],
        "field_paths": list(field_paths),
    }


def _sysmon_observation(
    records: dict[str, dict[str, Any]],
    record_id: str,
    summary: str,
    detail_fields: tuple[str, ...],
) -> dict[str, Any]:
    record = records[record_id]
    details = {field: record["data"].get(field, "") for field in detail_fields}
    return {
        "ref": f"fact:sysmon:{record_id}",
        "layer": "ObservedFact",
        "timestamp": record["timestamp"],
        "host": record["computer"],
        "event_id": record["event_id"],
        "summary": summary,
        "details": details,
        "source": _source(
            "windows-sysmon.log",
            record,
            *(f"$.EventData.{field}" for field in detail_fields),
        ),
    }


def _system_observation(
    records: dict[str, dict[str, Any]],
    record_id: str,
    summary: str,
    detail_fields: tuple[str, ...],
) -> dict[str, Any]:
    record = records[record_id]
    details = {field: record.get(field, "") for field in detail_fields}
    return {
        "ref": f"fact:system:{record_id}",
        "layer": "ObservedFact",
        "timestamp": record["source_timestamp"],
        "time_semantics": "source-local-unspecified",
        "host": record.get("ComputerName", ""),
        "event_id": record.get("EventCode", ""),
        "summary": summary,
        "details": details,
        "source": _source(
            "windows-system.log",
            record,
            *(f"$.{field}" for field in detail_fields),
        ),
    }


def _build_observations(
    sysmon: dict[str, dict[str, Any]], system: dict[str, dict[str, Any]]
) -> tuple[dict[str, Any], ...]:
    return (
        _sysmon_observation(
            sysmon,
            "8385",
            "PowerShell spawned cmd.exe for an Atomic Red Team service-path test.",
            ("Image", "CommandLine", "User", "ParentImage"),
        ),
        _sysmon_observation(
            sysmon,
            "8399",
            "cmd.exe wrote the service payload into a path containing a space.",
            ("Image", "TargetFilename", "CreationUtcTime"),
        ),
        _sysmon_observation(
            sysmon,
            "8401",
            "sc.exe created the auto-start Example Service with an unquoted binary path.",
            ("Image", "CommandLine", "User", "ParentImage"),
        ),
        _system_observation(
            system,
            "84021",
            "Service Control Manager recorded installation of Example Service.",
            (
                "Service Name",
                "Service File Name",
                "Service Type",
                "Service Start Type",
                "Service Account",
            ),
        ),
        _sysmon_observation(
            sysmon,
            "8417",
            "The service ImagePath registry value referenced the unquoted spaced path.",
            ("Image", "TargetObject", "Details"),
        ),
        _sysmon_observation(
            sysmon,
            "8420",
            "sc.exe started Example Service under the administrator session.",
            ("Image", "CommandLine", "User", "ParentImage"),
        ),
        _system_observation(
            system,
            "84022",
            "Service Control Manager recorded Example Service entering the running state.",
            ("Message",),
        ),
        _sysmon_observation(
            sysmon,
            "8433",
            "services.exe launched C:\\program.exe as SYSTEM while the command line named the "
            "spaced service path, demonstrating unquoted service path resolution.",
            (
                "Image",
                "CommandLine",
                "User",
                "IntegrityLevel",
                "ParentImage",
                "Hashes",
            ),
        ),
        _system_observation(
            system,
            "84023",
            "Service Control Manager recorded Example Service stopping four seconds later.",
            ("Message",),
        ),
        _sysmon_observation(
            sysmon,
            "8716",
            "The test cleanup deleted the Example Service registry key.",
            ("Image", "TargetObject", "EventType"),
        ),
    )


def _build_graph() -> tuple[tuple[dict[str, Any], ...], tuple[dict[str, Any], ...]]:
    nodes = (
        {"ref": "dataset:splunk-service", "type": "DATASET", "label": "Splunk Attack Data"},
        {"ref": "alert:new-service", "type": "ALERT", "label": "New auto-start service"},
        {"ref": "host:win-dc-533", "type": "HOST", "label": "win-dc-533.attackrange.local"},
        {"ref": "account:administrator", "type": "ACCOUNT", "label": "ATTACKRANGE\\Administrator"},
        {"ref": "process:powershell", "type": "PROCESS", "label": "powershell.exe"},
        {"ref": "process:cmd-4420", "type": "PROCESS", "label": "cmd.exe (PID 4420)"},
        {
            "ref": "file:windows-service",
            "type": "FILE",
            "label": "C:\\Program Files\\windows_service.exe",
        },
        {"ref": "process:sc-create", "type": "PROCESS", "label": "sc.exe create"},
        {"ref": "service:example", "type": "SERVICE", "label": "Example Service"},
        {"ref": "process:program-3612", "type": "PROCESS", "label": "C:\\program.exe (PID 3612)"},
        {"ref": "account:system", "type": "ACCOUNT", "label": "NT AUTHORITY\\SYSTEM"},
        {"ref": "technique:T1574.009", "type": "ATTACK_TECHNIQUE", "label": "T1574.009"},
        {"ref": "technique:T1543.003", "type": "ATTACK_TECHNIQUE", "label": "T1543.003"},
    )
    edges = (
        {"source": "alert:new-service", "target": "host:win-dc-533", "type": "OBSERVED_ON"},
        {
            "source": "process:powershell",
            "target": "process:cmd-4420",
            "type": "SPAWNED",
            "supported_by": ["fact:sysmon:8385"],
        },
        {
            "source": "process:cmd-4420",
            "target": "file:windows-service",
            "type": "WROTE",
            "supported_by": ["fact:sysmon:8399"],
        },
        {
            "source": "process:cmd-4420",
            "target": "process:sc-create",
            "type": "SPAWNED",
            "supported_by": ["fact:sysmon:8401"],
        },
        {
            "source": "process:sc-create",
            "target": "service:example",
            "type": "CREATED",
            "supported_by": ["fact:sysmon:8401", "fact:system:84021"],
        },
        {
            "source": "service:example",
            "target": "file:windows-service",
            "type": "REFERENCES_UNQUOTED_PATH",
            "supported_by": ["fact:system:84021", "fact:sysmon:8417"],
        },
        {
            "source": "service:example",
            "target": "process:program-3612",
            "type": "LAUNCHED_AS_PATH_PREFIX",
            "supported_by": ["fact:system:84022", "fact:sysmon:8433"],
        },
        {
            "source": "process:program-3612",
            "target": "account:system",
            "type": "RAN_AS",
            "supported_by": ["fact:sysmon:8433"],
        },
        {
            "source": "technique:T1574.009",
            "target": "service:example",
            "type": "DEMONSTRATED_BY_OBSERVED_COMMAND",
            "supported_by": ["fact:sysmon:8385", "fact:sysmon:8433"],
        },
        {
            "source": "technique:T1543.003",
            "target": "alert:new-service",
            "type": "UPSTREAM_METADATA_REFERENCE",
        },
    )
    return nodes, edges


@lru_cache(maxsize=4)
def load_public_dataset(root: Path | None = None) -> PublicDatasetProjection:
    source_root = root or dataset_root()
    verified_files = list(verify_dataset(source_root))
    record_counts = {
        "windows-powershell.log": _count_records(source_root / "windows-powershell.log"),
        "windows-security.log": _count_records(source_root / "windows-security.log"),
        "windows-sysmon.log": _count_records(
            source_root / "windows-sysmon.log", xml_lines=True
        ),
        "windows-system.log": _count_records(source_root / "windows-system.log"),
    }
    for item in verified_files:
        if item["name"] in record_counts:
            item["record_count"] = record_counts[item["name"]]

    sysmon = _read_sysmon_records(source_root / "windows-sysmon.log")
    system = _read_system_records(source_root / "windows-system.log")
    observations = _build_observations(sysmon, system)
    nodes, edges = _build_graph()
    provenance = {
        "id": DATASET_ID,
        "title": "Splunk Attack Data: First Time Windows Service",
        "repository": DATASET_REPOSITORY,
        "dataset_page": DATASET_PAGE,
        "commit": DATASET_COMMIT,
        "license": "Apache-2.0",
        "upstream_dataset_id": "cc9b2672-efc9-11eb-926b-550bf0943fbb",
        "environment": "attack_range",
        "files": verified_files,
    }
    alert = {
        "ref": "alert:new-service",
        "layer": "ExternalClaim",
        "title": "Example Service installed as an auto-start LocalSystem service",
        "upstream_reference": "MITRE ATT&CK T1543.003",
        "observed_test_reference": "Atomic Red Team T1574.009",
        "source": {"file": "dataset.yml", "commit": DATASET_COMMIT},
    }
    limitations = (
        "The dataset is an attack-range simulation, not evidence of a real compromise.",
        "The selected files contain endpoint logs but no network perimeter or "
        "initial-access telemetry.",
        "The observed service execution chain can be established; the intrusion origin cannot.",
    )
    return PublicDatasetProjection(provenance, alert, observations, nodes, edges, limitations)


def try_load_public_dataset(root: Path | None = None) -> PublicDatasetProjection | None:
    try:
        return load_public_dataset(root)
    except DemoDatasetError:
        return None
