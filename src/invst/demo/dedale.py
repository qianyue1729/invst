"""Download, verify, partition, and scan the bounded DEDALE demo corpus."""

from __future__ import annotations

import bz2
import csv
import gzip
import hashlib
import io
import json
import os
import re
import shutil
import subprocess
import time
import zipfile
from collections import OrderedDict, defaultdict
from collections.abc import Iterable, Iterator, Mapping
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from itertools import chain
from pathlib import Path
from typing import IO, Any, TextIO

import httpx

DEDALE_SCENARIO_ID = "dedale-apt-2.5g"
DEDALE_DOI = "doi:10.57745/Y5JLDG"
DEDALE_DATASET_PAGE = (
    "https://entrepot.recherche.data.gouv.fr/dataset.xhtml?persistentId=doi%3A10.57745%2FY5JLDG"
)
DEDALE_REPOSITORY = "https://dedale.inria.fr/download.html"
DEDALE_API_ROOT = "https://entrepot.recherche.data.gouv.fr/api/access/datafile"


@dataclass(frozen=True, slots=True)
class DedaleFile:
    datafile_id: int
    name: str
    size: int
    md5: str
    source: str

    @property
    def url(self) -> str:
        return f"{DEDALE_API_ROOT}/{self.datafile_id}"


DEDALE_FILES = (
    DedaleFile(
        717873,
        "cicflowmeter_orange_servers.zip",
        1_823_763_749,
        "2b3a308544666179dbc73704e540c96c",
        "cicflowmeter_orange_servers",
    ),
    DedaleFile(
        717876,
        "zeek_orange_dmz.zip",
        415_796_741,
        "c9eeda34bb1a1591fe1874718bdc192f",
        "zeek_orange_dmz",
    ),
    DedaleFile(
        717872,
        "cicflowmeter_orange_dmz.zip",
        279_861_801,
        "1dcf7d161f595c0d11c186d7255a5e75",
        "cicflowmeter_orange_dmz",
    ),
    DedaleFile(
        717890,
        "system_logs_syslog.zip",
        125_537_856,
        "8223168b7cf857c40a2f0d84a1eab885",
        "system_logs_syslog",
    ),
    DedaleFile(
        717879,
        "suricata_alerts.zip",
        24_596_811,
        "3e824b0967e2e397eac04c8c253db842",
        "suricata_alerts",
    ),
    DedaleFile(
        717880,
        "userbehaviour_logs.zip",
        22_196_076,
        "25c891442f693c4f525f930d17fedb4a",
        "userbehaviour_logs",
    ),
    DedaleFile(
        717882,
        "system_logs_labels.zip",
        2_669_407,
        "455d0a7042531eff74285006f97822e4",
        "system_logs_labels",
    ),
)


class DedaleDatasetError(RuntimeError):
    """The DEDALE corpus is absent, corrupt, or not partitioned."""


@dataclass(frozen=True, slots=True)
class DedaleFieldQuery:
    """A bounded, field-aware query over normalized DEDALE partitions."""

    sources: tuple[str, ...]
    start: str
    end: str
    hosts: tuple[str, ...] = ()
    ips: tuple[str, ...] = ()
    processes: tuple[str, ...] = ()
    usernames: tuple[str, ...] = ()
    event_types: tuple[str, ...] = ()
    text_terms: tuple[str, ...] = ()
    partition_hosts: tuple[str, ...] = ()
    exclude_observation_refs: tuple[str, ...] = ()
    max_results: int = 20
    max_compressed_bytes: int = 0
    max_scanned_rows: int = 0

    def __post_init__(self) -> None:
        if not self.sources:
            raise ValueError("DEDALE field query requires at least one source")
        if self.max_results < 1:
            raise ValueError("DEDALE field query max_results must be >= 1")
        if self.max_compressed_bytes < 0:
            raise ValueError("DEDALE field query max_compressed_bytes must be >= 0")
        if self.max_scanned_rows < 0:
            raise ValueError("DEDALE field query max_scanned_rows must be >= 0")


def _digest(path: Path, algorithm: str) -> str:
    digest = hashlib.new(algorithm)
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(8 * 1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def verify_dedale_archives(root: Path) -> tuple[dict[str, Any], ...]:
    """Verify all seven pinned objects and return provenance-ready metadata."""

    raw_root = root / "raw"
    provenance_path = root / "provenance.json"
    recorded: dict[str, Any] = {}
    if provenance_path.is_file():
        recorded = json.loads(provenance_path.read_text(encoding="utf-8-sig"))
    sha_by_name = {
        str(item.get("name")): str(item.get("sha256"))
        for item in recorded.get("files", [])
        if item.get("sha256")
    }
    verified: list[dict[str, Any]] = []
    for item in DEDALE_FILES:
        path = raw_root / item.name
        if not path.is_file():
            raise DedaleDatasetError(
                f"DEDALE archive is missing: {item.name}; run "
                "scripts/setup-demo-dataset.ps1 -Scenario dedale"
            )
        if path.stat().st_size != item.size:
            raise DedaleDatasetError(f"DEDALE size mismatch: {item.name}")
        if _digest(path, "md5") != item.md5:
            raise DedaleDatasetError(f"DEDALE MD5 mismatch: {item.name}")
        sha256 = sha_by_name.get(item.name) or _digest(path, "sha256")
        verified.append(
            {
                "datafile_id": item.datafile_id,
                "name": item.name,
                "bytes": item.size,
                "md5": item.md5,
                "sha256": sha256,
                "format": "zip",
                "source": item.source,
            }
        )
    return tuple(verified)


def _signed_download_url(item: DedaleFile) -> str:
    for attempt in range(1, 9):
        try:
            with httpx.Client(follow_redirects=False, timeout=60) as client:
                response = client.get(item.url, headers={"Range": "bytes=0-0"})
                if response.status_code != 303:
                    response.raise_for_status()
            location = response.headers.get("location")
            if response.status_code != 303 or not location:
                raise DedaleDatasetError(
                    f"DEDALE API did not return a signed object URL for {item.name}"
                )
            return location
        except (httpx.HTTPError, DedaleDatasetError):
            if attempt == 8:
                raise
            time.sleep(min(attempt * 2, 15))
    raise AssertionError("unreachable signed URL retry state")


def _download_part(*, url: str, part_path: Path, start: int, end: int, retries: int = 8) -> None:
    expected = end - start + 1
    for attempt in range(1, retries + 1):
        existing = part_path.stat().st_size if part_path.exists() else 0
        if existing == expected:
            return
        if existing > expected:
            part_path.unlink()
            existing = 0
        tail = part_path.with_suffix(".tail")
        if tail.exists():
            with part_path.open("ab") as output, tail.open("rb") as stream:
                shutil.copyfileobj(stream, output, length=1024 * 1024)
            tail.unlink()
            existing = part_path.stat().st_size
            if existing >= expected:
                break
        try:
            subprocess.run(
                [
                    "curl.exe",
                    "--location",
                    "--fail",
                    "--silent",
                    "--show-error",
                    "--range",
                    f"{start + existing}-{end}",
                    "--output",
                    str(tail),
                    url,
                ],
                check=True,
                timeout=900,
            )
            with part_path.open("ab") as output, tail.open("rb") as stream:
                shutil.copyfileobj(stream, output, length=1024 * 1024)
            tail.unlink()
        except Exception:
            if tail.exists() and tail.stat().st_size:
                with part_path.open("ab") as output, tail.open("rb") as stream:
                    shutil.copyfileobj(stream, output, length=1024 * 1024)
                tail.unlink()
            if attempt == retries:
                raise
            time.sleep(min(attempt * 2, 15))
    if part_path.stat().st_size != expected:
        raise DedaleDatasetError(f"incomplete range part: {part_path.name}")


def download_dedale_archives(
    root: Path,
    *,
    connections: int = 8,
    part_size: int = 32 * 1024 * 1024,
    mirror_root: str = "",
) -> tuple[dict[str, Any], ...]:
    """Download all pinned objects with resumable concurrent byte ranges."""

    if connections < 1 or part_size < 1024 * 1024:
        raise ValueError("connections must be positive and part_size must be at least 1 MiB")
    root = root.resolve()
    raw_root = root / "raw"
    parts_root = root / ".download-parts"
    raw_root.mkdir(parents=True, exist_ok=True)
    parts_root.mkdir(parents=True, exist_ok=True)
    completed: list[dict[str, Any]] = []
    for item in DEDALE_FILES:
        target = raw_root / item.name
        if (
            target.is_file()
            and target.stat().st_size == item.size
            and _digest(target, "md5") == item.md5
        ):
            completed.append(
                {
                    "datafile_id": item.datafile_id,
                    "name": item.name,
                    "bytes": item.size,
                    "md5": item.md5,
                    "sha256": _digest(target, "sha256"),
                    "source": item.source,
                    "verified": True,
                }
            )
            print(f"Verified existing {item.name} ({item.size:,} bytes)", flush=True)
            continue

        item_parts = parts_root / item.name
        item_parts.mkdir(parents=True, exist_ok=True)
        ranges = [
            (index, start, min(start + part_size - 1, item.size - 1))
            for index, start in enumerate(range(0, item.size, part_size))
        ]
        signed_url = (
            f"{mirror_root.rstrip('/')}/{item.name}"
            if mirror_root.strip()
            else _signed_download_url(item)
        )
        print(
            f"Downloading {item.name}: {item.size:,} bytes in {len(ranges)} resumable ranges",
            flush=True,
        )
        with ThreadPoolExecutor(max_workers=connections) as pool:
            futures = {
                pool.submit(
                    _download_part,
                    url=signed_url,
                    part_path=item_parts / f"part-{index:05d}",
                    start=start,
                    end=end,
                ): index
                for index, start, end in ranges
            }
            for done, future in enumerate(as_completed(futures), start=1):
                future.result()
                if done == len(futures) or done % max(1, connections) == 0:
                    print(f"  ranges complete: {done}/{len(futures)}", flush=True)

        assembled = raw_root / f"{item.name}.download"
        with assembled.open("wb") as output:
            for index, start, end in ranges:
                part = item_parts / f"part-{index:05d}"
                if part.stat().st_size != end - start + 1:
                    raise DedaleDatasetError(f"incomplete range part: {part.name}")
                with part.open("rb") as stream:
                    shutil.copyfileobj(stream, output, length=8 * 1024 * 1024)
        if assembled.stat().st_size != item.size or _digest(assembled, "md5") != item.md5:
            raise DedaleDatasetError(f"assembled DEDALE object failed MD5: {item.name}")
        sha256 = _digest(assembled, "sha256")
        os.replace(assembled, target)
        shutil.rmtree(item_parts)
        completed.append(
            {
                "datafile_id": item.datafile_id,
                "name": item.name,
                "bytes": item.size,
                "md5": item.md5,
                "sha256": sha256,
                "source": item.source,
                "verified": True,
            }
        )
        print(f"Verified {item.name} MD5={item.md5}", flush=True)
    return tuple(completed)


def write_dedale_provenance(root: Path, files: Iterable[Mapping[str, Any]]) -> Path:
    path = root / "provenance.json"
    payload = {
        "contract_version": "public-demo-dataset-provenance.v1",
        "dataset_id": DEDALE_SCENARIO_ID,
        "upstream_dataset_id": DEDALE_DOI,
        "repository": DEDALE_REPOSITORY,
        "dataset_page": DEDALE_DATASET_PAGE,
        "license": "CC-BY-4.0",
        "verified_at": datetime.now(UTC).isoformat(),
        "files": list(files),
    }
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return path


def _nested(record: Mapping[str, Any], *paths: str) -> Any:
    for path in paths:
        direct = record.get(path)
        if direct not in (None, "", [], {}):
            return direct
        value: Any = record
        for key in path.split("."):
            if not isinstance(value, Mapping) or key not in value:
                value = None
                break
            value = value[key]
        if value not in (None, "", [], {}):
            return value
    return None


def _timestamp(value: Any) -> str:
    if isinstance(value, (int, float)) or (
        isinstance(value, str) and re.fullmatch(r"\d{9,}(?:\.\d+)?", value.strip())
    ):
        try:
            epoch = float(value)
            if epoch > 100_000_000_000:
                epoch /= 1000
            return datetime.fromtimestamp(epoch, tz=UTC).isoformat().replace("+00:00", "Z")
        except (OverflowError, ValueError):
            pass
    text = str(value or "").strip()
    return text or "unknown"


def _safe_partition(value: Any, *, fallback: str) -> str:
    text = str(value or fallback).strip().lower()
    text = re.sub(r"[^a-z0-9._-]+", "_", text).strip("._-")
    return (text or fallback)[:96]


def _normalize_record(
    record: Mapping[str, Any], *, source: str, member: str, row_number: int
) -> dict[str, Any]:
    timestamp = _timestamp(
        _nested(
            record,
            "@timestamp",
            "timestamp",
            "ts",
            "flow_start",
            "Flow Start",
            "Date first packet",
            "datetime",
            "event_time",
            "time",
        )
    )
    host = _nested(
        record,
        "host.name",
        "host.hostname",
        "host",
        "agent.hostname",
        "computer_name",
        "ComputerName",
        "hostname",
        "destination.ip",
        "dst_ip",
        "ip_dst",
        "dest_ip",
        "Destination IP",
        "Dst IP",
        "id.resp_h",
    )
    event_id = _nested(
        record,
        "event.code",
        "event.action",
        "alert.signature_id",
        "signature_id",
        "event_type",
        "proto",
        "Protocol",
    )
    summary = _nested(
        record,
        "message",
        "alert.signature",
        "event.action",
        "event.original",
        "uri",
        "service",
    )
    if not summary:
        pairs = list(record.items())[:8]
        summary = ", ".join(f"{key}={value}" for key, value in pairs)
    return {
        "timestamp": timestamp,
        "host": str(host or "network"),
        "event_id": str(event_id or "event"),
        "summary": str(summary)[:4000],
        "details": dict(record),
        "source": {
            "dataset": DEDALE_SCENARIO_ID,
            "source": source,
            "archive_member": member,
            "row": row_number,
        },
        "layer": "ObservedFact",
    }


def _iter_json_lines(stream: IO[bytes]) -> Iterator[Mapping[str, Any]]:
    text = io.TextIOWrapper(stream, encoding="utf-8-sig", errors="replace")
    for line in text:
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        try:
            value = json.loads(stripped)
        except json.JSONDecodeError:
            yield {"message": stripped}
            continue
        if isinstance(value, Mapping):
            yield value


def _iter_json(stream: IO[bytes]) -> Iterator[Mapping[str, Any]]:
    text = io.TextIOWrapper(stream, encoding="utf-8-sig", errors="replace")
    first = text.readline()
    try:
        first_value = json.loads(first)
    except json.JSONDecodeError:
        first_value = None
    if isinstance(first_value, Mapping):
        yield first_value
        for line in text:
            stripped = line.strip()
            if not stripped:
                continue
            value = json.loads(stripped)
            if isinstance(value, Mapping):
                yield value
        return
    value = json.loads(first + text.read())
    if isinstance(value, Mapping):
        yield value
    elif isinstance(value, list):
        yield from (item for item in value if isinstance(item, Mapping))


def _iter_csv(stream: IO[bytes]) -> Iterator[Mapping[str, Any]]:
    text = io.TextIOWrapper(stream, encoding="utf-8-sig", errors="replace", newline="")
    sample_lines = [text.readline() for _ in range(10)]
    sample = "".join(sample_lines)
    try:
        dialect = csv.Sniffer().sniff(sample, delimiters=",;\t|")
    except csv.Error:
        dialect = csv.excel
    yield from csv.DictReader(chain(sample_lines, text), dialect=dialect)


def _iter_zeek_or_text(stream: IO[bytes]) -> Iterator[Mapping[str, Any]]:
    text = io.TextIOWrapper(stream, encoding="utf-8-sig", errors="replace")
    fields: list[str] = []
    separator = "\t"
    for line in text:
        stripped = line.rstrip("\r\n")
        if not stripped:
            continue
        if stripped.startswith("#separator "):
            encoded = stripped.split(" ", 1)[1]
            try:
                separator = bytes(encoded, "ascii").decode("unicode_escape")
            except UnicodeDecodeError:
                separator = "\t"
            continue
        if stripped.startswith("#fields"):
            fields = stripped.split(separator)[1:]
            continue
        if stripped.startswith("#"):
            continue
        if fields:
            values = stripped.split(separator)
            yield dict(zip(fields, values, strict=False))
        else:
            yield {"message": stripped}


def _member_records(member: str, stream: IO[bytes]) -> Iterator[Mapping[str, Any]]:
    suffix = Path(member).suffix.lower()
    if suffix == ".bz2":
        with bz2.BZ2File(stream) as decompressed:
            yield from _member_records(str(Path(member).with_suffix("")), decompressed)
    elif suffix in {".jsonl", ".ndjson"}:
        yield from _iter_json_lines(stream)
    elif suffix == ".json":
        yield from _iter_json(stream)
    elif suffix in {".csv", ".tsv"}:
        yield from _iter_csv(stream)
    elif suffix in {".log", ".txt"}:
        yield from _iter_zeek_or_text(stream)


@dataclass(slots=True)
class _PartitionState:
    part: int = 0
    uncompressed_bytes: int = 0
    rows: int = 0


class _PartitionWriter:
    def __init__(self, root: Path, *, part_bytes: int, max_open: int = 24) -> None:
        self.root = root
        self.part_bytes = part_bytes
        self.max_open = max_open
        self.states: dict[tuple[str, str, str], _PartitionState] = defaultdict(_PartitionState)
        self.streams: OrderedDict[tuple[str, str, str], TextIO] = OrderedDict()

    def _path(self, key: tuple[str, str, str], part: int) -> Path:
        source, date, host = key
        return (
            self.root
            / f"source={source}"
            / f"date={date}"
            / f"host={host}"
            / f"part-{part:05d}.jsonl.gz"
        )

    def _stream(self, key: tuple[str, str, str]) -> TextIO:
        existing = self.streams.pop(key, None)
        if existing is not None:
            self.streams[key] = existing
            return existing
        if len(self.streams) >= self.max_open:
            _, evicted = self.streams.popitem(last=False)
            evicted.close()
        state = self.states[key]
        path = self._path(key, state.part)
        path.parent.mkdir(parents=True, exist_ok=True)
        stream = gzip.open(  # noqa: SIM115 - LRU owns and closes persistent writers.
            path, mode="at", encoding="utf-8", compresslevel=1
        )
        self.streams[key] = stream
        return stream

    def write(self, record: Mapping[str, Any]) -> None:
        source = _safe_partition(record["source"]["source"], fallback="unknown")
        timestamp = str(record["timestamp"])
        date_match = re.match(r"(\d{4}-\d{2}-\d{2})", timestamp)
        date = date_match.group(1) if date_match else "unknown"
        host = _safe_partition(record["host"], fallback="network")
        key = source, date, host
        line = json.dumps(record, ensure_ascii=False, separators=(",", ":")) + "\n"
        size = len(line.encode("utf-8"))
        state = self.states[key]
        if state.uncompressed_bytes and state.uncompressed_bytes + size > self.part_bytes:
            stream = self.streams.pop(key, None)
            if stream is not None:
                stream.close()
            state.part += 1
            state.uncompressed_bytes = 0
        self._stream(key).write(line)
        state.uncompressed_bytes += size
        state.rows += 1

    def close(self) -> None:
        for stream in self.streams.values():
            stream.close()
        self.streams.clear()


def partition_dedale_archives(root: Path, *, part_bytes: int = 32 * 1024 * 1024) -> dict[str, Any]:
    """Stream all supported archive members into source/date/host gzip JSONL partitions."""

    verified = verify_dedale_archives(root)
    building = root / "partitioned.building"
    output = root / "partitioned"
    if building.exists():
        shutil.rmtree(building)
    building.mkdir(parents=True)
    writer = _PartitionWriter(building, part_bytes=part_bytes)
    source_rows: dict[str, int] = defaultdict(int)
    member_rows: dict[str, int] = defaultdict(int)
    started = time.perf_counter()
    try:
        for item in DEDALE_FILES:
            archive = root / "raw" / item.name
            print(f"Partitioning {item.name}", flush=True)
            with zipfile.ZipFile(archive) as zipped:
                for info in zipped.infolist():
                    if info.is_dir() or Path(info.filename).suffix.lower() not in {
                        ".csv",
                        ".bz2",
                        ".json",
                        ".jsonl",
                        ".log",
                        ".ndjson",
                        ".tsv",
                        ".txt",
                    }:
                        continue
                    with zipped.open(info) as stream:
                        for row_number, record in enumerate(
                            _member_records(info.filename, stream), start=1
                        ):
                            writer.write(
                                _normalize_record(
                                    record,
                                    source=item.source,
                                    member=info.filename,
                                    row_number=row_number,
                                )
                            )
                            source_rows[item.source] += 1
                            member_rows[f"{item.source}:{info.filename}"] += 1
            print(f"  rows: {source_rows[item.source]:,}", flush=True)
    finally:
        writer.close()

    partitions: list[dict[str, Any]] = []
    for path in sorted(building.rglob("*.jsonl.gz")):
        relative = path.relative_to(building)
        parts = relative.parts
        partitions.append(
            {
                "path": relative.as_posix(),
                "source": parts[0].split("=", 1)[1],
                "date": parts[1].split("=", 1)[1],
                "host": parts[2].split("=", 1)[1],
                "compressed_bytes": path.stat().st_size,
            }
        )
    manifest = {
        "contract_version": "dedale-partition-manifest.v1",
        "dataset_id": DEDALE_SCENARIO_ID,
        "partition_format": "gzip-jsonl",
        "partition_keys": ["source", "date", "host"],
        "created_at": datetime.now(UTC).isoformat(),
        "elapsed_seconds": round(time.perf_counter() - started, 3),
        "raw_files": list(verified),
        "rows": sum(source_rows.values()),
        "rows_by_source": dict(sorted(source_rows.items())),
        "rows_by_member": dict(sorted(member_rows.items())),
        "partition_count": len(partitions),
        "partitioned_bytes": sum(item["compressed_bytes"] for item in partitions),
        "partitions": partitions,
    }
    (building / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    backup = root / "partitioned.previous"
    if backup.exists():
        shutil.rmtree(backup)
    if output.exists():
        os.replace(output, backup)
    os.replace(building, output)
    if backup.exists():
        shutil.rmtree(backup)
    return manifest


def load_partition_manifest(root: Path) -> dict[str, Any]:
    path = root / "partitioned" / "manifest.json"
    if not path.is_file():
        raise DedaleDatasetError(
            "DEDALE partition manifest is missing; run "
            "scripts/setup-demo-dataset.ps1 -Scenario dedale"
        )
    manifest = json.loads(path.read_text(encoding="utf-8"))
    if manifest.get("contract_version") != "dedale-partition-manifest.v1":
        raise DedaleDatasetError("unsupported DEDALE partition manifest")
    if manifest.get("dataset_id") != DEDALE_SCENARIO_ID:
        raise DedaleDatasetError("DEDALE partition manifest has the wrong dataset id")
    if manifest.get("partition_format") != "gzip-jsonl":
        raise DedaleDatasetError("DEDALE partition manifest is not gzip-JSONL")
    if manifest.get("partition_keys") != ["source", "date", "host"]:
        raise DedaleDatasetError("DEDALE partition manifest has unsupported partition keys")
    expected = {item.source for item in DEDALE_FILES}
    if set(manifest.get("rows_by_source", {})) != expected:
        raise DedaleDatasetError("DEDALE partition manifest does not cover all seven sources")
    partitions = manifest.get("partitions")
    if not isinstance(partitions, list) or any(
        not isinstance(item, Mapping) for item in partitions
    ):
        raise DedaleDatasetError("DEDALE partition manifest has invalid partition entries")
    return manifest


def _partition_path(root: Path, item: Mapping[str, Any]) -> Path:
    """Resolve one manifest entry without permitting symlink or traversal escape."""

    partition_root = (root / "partitioned").resolve()
    relative = Path(str(item.get("path", "")))
    if relative.is_absolute() or not relative.parts:
        raise DedaleDatasetError("DEDALE partition path is outside the read-only root")
    path = (partition_root / relative).resolve()
    try:
        path.relative_to(partition_root)
    except ValueError as error:
        raise DedaleDatasetError(
            "DEDALE partition path escapes the read-only root"
        ) from error
    if path.suffixes[-2:] != [".jsonl", ".gz"]:
        raise DedaleDatasetError("DEDALE partition path is not gzip-JSONL")
    expected_prefix = (
        f"source={item.get('source', '')}",
        f"date={item.get('date', '')}",
        f"host={item.get('host', '')}",
    )
    if relative.parts[:3] != expected_prefix:
        raise DedaleDatasetError("DEDALE partition path metadata does not match its scope")
    if not path.is_file():
        raise DedaleDatasetError("DEDALE partition file is missing from the read-only root")
    return path


def scan_dedale_partitions(
    root: Path,
    *,
    sources: Iterable[str],
    max_compressed_bytes: int,
) -> dict[str, Any]:
    """Read/decompress bounded partitions and return pressure metrics."""

    manifest = load_partition_manifest(root)
    source_set = {_safe_partition(item, fallback="unknown") for item in sources}
    candidates = [item for item in manifest["partitions"] if item["source"] in source_set]
    missing_sources = source_set - {str(item["source"]) for item in candidates}
    if missing_sources:
        raise DedaleDatasetError(
            f"no DEDALE partitions for sources: {sorted(missing_sources)}"
        )
    by_source: dict[str, list[dict[str, Any]]] = {
        source: [item for item in candidates if item["source"] == source]
        for source in sorted(source_set)
    }
    candidates = []
    for index in range(max(map(len, by_source.values()))):
        candidates.extend(
            values[index] for values in by_source.values() if index < len(values)
        )
    rows = 0
    compressed_bytes = 0
    uncompressed_bytes = 0
    files = 0
    scanned_sources: set[str] = set()
    started = time.perf_counter()
    for item in candidates:
        size = int(item["compressed_bytes"])
        if (
            files
            and max_compressed_bytes > 0
            and compressed_bytes + size > max_compressed_bytes
            and str(item["source"]) in scanned_sources
        ):
            break
        path = _partition_path(root, item)
        with gzip.open(path, "rb") as stream:
            for line in stream:
                rows += 1
                uncompressed_bytes += len(line)
        compressed_bytes += size
        files += 1
        scanned_sources.add(str(item["source"]))
    elapsed = time.perf_counter() - started
    return {
        "contract_version": "dedale-pressure-scan.v1",
        "sources": sorted(source_set),
        "sources_scanned": sorted(scanned_sources),
        "files_scanned": files,
        "rows_scanned": rows,
        "compressed_bytes_scanned": compressed_bytes,
        "uncompressed_bytes_scanned": uncompressed_bytes,
        "elapsed_ms": round(elapsed * 1000, 3),
        "compressed_mib_per_second": round(
            compressed_bytes / 1024 / 1024 / elapsed if elapsed else 0.0, 3
        ),
        "scan_limit_bytes": max_compressed_bytes,
        "truncated": files < len(candidates),
    }


_GROUND_TRUTH_ONLY_KEYS = frozenset(
    {
        "label",
        "labels",
        "step",
        "attack_step",
        "tactic",
        "technique",
        "comments",
        "ground_truth",
        "ground_truth_class",
        "expected_observation_ref",
        "expected_observation_refs",
        "expected_path",
        "hidden_path",
        "hidden_paths",
        "ssh_answer",
        "scp_answer",
    }
)
_GROUND_TRUTH_ONLY_KEY_TOKENS = frozenset(
    "".join(character for character in key if character.isalnum())
    for key in _GROUND_TRUTH_ONLY_KEYS
)
_IP_PATTERN = re.compile(r"(?<![0-9.])(?:\d{1,3}\.){3}\d{1,3}(?![0-9.])")


def _query_datetime(value: str) -> datetime:
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=UTC)


def _query_dates(start: datetime, end: datetime) -> set[str]:
    values: set[str] = set()
    current: date = start.date()
    while current <= end.date():
        values.add(current.isoformat())
        current += timedelta(days=1)
    return values


def _leaf_strings(value: Any) -> list[str]:
    if value is None:
        return []
    if isinstance(value, Mapping):
        output: list[str] = []
        for nested in value.values():
            output.extend(_leaf_strings(nested))
        return output
    if isinstance(value, (list, tuple, set)):
        output = []
        for nested in value:
            output.extend(_leaf_strings(nested))
        return output
    text = str(value).strip()
    return [text] if text and text != "-" else []


def _field_strings(record: Mapping[str, Any], *paths: str) -> list[str]:
    values: list[str] = []
    for path in paths:
        values.extend(_leaf_strings(_nested(record, path)))
    return list(dict.fromkeys(values))


def _process_name(value: str) -> str:
    return value.strip().replace("\\", "/").rsplit("/", maxsplit=1)[-1].casefold()


def parse_dedale_fields(record: Mapping[str, Any]) -> dict[str, list[str]]:
    """Extract stable query dimensions without consulting DEDALE labels."""

    details = record.get("details", {})
    if not isinstance(details, Mapping):
        details = {}
    hosts = _field_strings(
        record,
        "host",
        "details.host.name",
        "details.host.hostname",
        "details.agent.hostname",
        "details.winlog.computer_name",
        "details.logsource",
        "details.hostname",
        "details.server_nb_computer_name",
        "details.server_dns_computer_name",
    )
    processes = _field_strings(
        record,
        "details.process.name",
        "details.process.executable",
        "details.process.parent.name",
        "details.process.parent.executable",
        "details.program",
    )
    usernames = _field_strings(
        record,
        "details.username",
        "details.user.name",
        "details.user.audit.name",
        "details.user.effective.name",
        "details.user.saved.name",
        "details.winlog.user.name",
        "details.winlog.event_data.User",
        "details.winlog.event_data.ParentUser",
    )
    event_types = _field_strings(
        record,
        "event_id",
        "details.event.action",
        "details.event.category",
        "details.event.code",
        "details.event.module",
        "details.event.provider",
        "details.event.type",
        "details.type",
        "details.program",
        "details.action",
        "details.proto",
    )
    ip_text = " ".join(
        _field_strings(
            record,
            "details.source.ip",
            "details.destination.ip",
            "details.client.ip",
            "details.server.ip",
            "details.id.orig_h",
            "details.id.resp_h",
            "details.ip_src",
            "details.ip_dst",
            "details.src_ip",
            "details.dst_ip",
            "details.process.args",
            "details.process.command_line",
            "details.process.parent.args",
            "details.process.parent.command_line",
        )
    )
    source = record.get("source", {})
    source_name = str(source.get("source", "")) if isinstance(source, Mapping) else ""
    if source_name != "system_logs_labels":
        ip_text += " " + str(record.get("summary", ""))
    ips = sorted(
        {
            candidate
            for candidate in _IP_PATTERN.findall(ip_text)
            if all(int(octet) <= 255 for octet in candidate.split("."))
        }
    )
    return {
        "hosts": list(dict.fromkeys(hosts)),
        "ips": ips,
        "processes": list(dict.fromkeys(processes)),
        "usernames": list(dict.fromkeys(usernames)),
        "event_types": list(dict.fromkeys(event_types)),
    }


def _sanitize_ground_truth(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {
            str(key): _sanitize_ground_truth(nested)
            for key, nested in value.items()
            if not any(
                token
                in "".join(
                    character.lower()
                    for character in str(key)
                    if character.isalnum()
                )
                for token in _GROUND_TRUTH_ONLY_KEY_TOKENS
            )
        }
    if isinstance(value, list):
        return [_sanitize_ground_truth(item) for item in value]
    return value


def _public_source(value: Any) -> dict[str, Any]:
    sanitized = _sanitize_ground_truth(value)
    if not isinstance(sanitized, dict):
        return {"source_locator_digest": hashlib.sha256(str(value).encode()).hexdigest()}
    if sanitized.get("source") != "system_logs_labels":
        return sanitized
    return {
        "dataset": str(sanitized.get("dataset", DEDALE_SCENARIO_ID)),
        "source": "system_endpoint_events",
    }


def _matching_values(
    requested: tuple[str, ...], available: Iterable[str], *, kind: str
) -> list[str]:
    available_values = list(available)
    matches: list[str] = []
    for query_value in requested:
        expected = query_value.strip().casefold()
        for actual_value in available_values:
            actual = actual_value.strip().casefold()
            if kind == "process":
                matched = _process_name(actual) == _process_name(expected)
            elif kind == "host":
                matched = actual == expected or actual.split(".", 1)[0] == expected.split(".", 1)[0]
            elif kind == "event":
                normalized_actual = re.sub(r"[\s-]+", "_", actual)
                normalized_expected = re.sub(r"[\s-]+", "_", expected)
                matched = (
                    normalized_expected == normalized_actual
                    or normalized_expected in normalized_actual
                )
            else:
                matched = actual == expected
            if matched and actual_value not in matches:
                matches.append(actual_value)
    return matches


def _field_query_match(
    record: Mapping[str, Any], query: DedaleFieldQuery
) -> tuple[bool, dict[str, list[str]], dict[str, list[str]]]:
    parsed = parse_dedale_fields(record)
    matches = {
        "hosts": _matching_values(query.hosts, parsed["hosts"], kind="host"),
        "ips": _matching_values(query.ips, parsed["ips"], kind="exact"),
        "processes": _matching_values(query.processes, parsed["processes"], kind="process"),
        "usernames": _matching_values(query.usernames, parsed["usernames"], kind="exact"),
        "event_types": _matching_values(
            query.event_types, parsed["event_types"], kind="event"
        ),
    }
    required = {
        "hosts": query.hosts,
        "ips": query.ips,
        "processes": query.processes,
        "usernames": query.usernames,
        "event_types": query.event_types,
    }
    if any(values and not matches[key] for key, values in required.items()):
        return False, parsed, matches
    searchable = json.dumps(record, ensure_ascii=False, sort_keys=True, default=str).casefold()
    if any(term.strip().casefold() not in searchable for term in query.text_terms if term.strip()):
        return False, parsed, matches
    return True, parsed, matches


def dedale_observation_ref(record: Mapping[str, Any]) -> str:
    """Return a stable opaque reference for one physical normalized row."""

    source = record.get("source", {})
    identity = {
        "source": source.get("source") if isinstance(source, Mapping) else None,
        "archive_member": source.get("archive_member") if isinstance(source, Mapping) else None,
        "row": source.get("row") if isinstance(source, Mapping) else None,
        "timestamp": record.get("timestamp"),
        "host": record.get("host"),
    }
    digest = hashlib.sha256(
        json.dumps(identity, ensure_ascii=False, sort_keys=True).encode("utf-8")
    ).hexdigest()
    return f"dedale-raw:{digest}"


def query_dedale_partitions(
    root: Path, query: DedaleFieldQuery
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Filter real partition rows and return only raw-derived, label-sanitized hits."""

    manifest = load_partition_manifest(root)
    start = _query_datetime(query.start)
    end = _query_datetime(query.end)
    if end < start:
        raise ValueError("DEDALE field query end must not precede start")
    dates = _query_dates(start, end)
    source_set = {_safe_partition(item, fallback="unknown") for item in query.sources}
    available_sources = set(manifest.get("rows_by_source", {}))
    missing_sources = source_set - available_sources
    if missing_sources:
        raise DedaleDatasetError(f"unknown DEDALE query sources: {sorted(missing_sources)}")
    partition_hosts = {
        _safe_partition(item, fallback="network") for item in query.partition_hosts
    }
    candidates = [
        item
        for item in manifest["partitions"]
        if item["source"] in source_set
        and item["date"] in dates
        and (not partition_hosts or item["host"] in partition_hosts)
    ]
    candidates.sort(key=lambda item: (item["date"], item["source"], item["host"], item["path"]))
    excluded = set(query.exclude_observation_refs)
    records: list[dict[str, Any]] = []
    semantic_digests: set[str] = set()
    files = 0
    rows = 0
    compressed_bytes = 0
    uncompressed_bytes = 0
    parsed_rows = 0
    matched_rows = 0
    started = time.perf_counter()
    truncated_by_bytes = False
    truncated_by_rows = False
    for item in candidates:
        size = int(item["compressed_bytes"])
        if (
            query.max_compressed_bytes
            and compressed_bytes + size > query.max_compressed_bytes
        ):
            truncated_by_bytes = True
            break
        path = _partition_path(root, item)
        with gzip.open(path, "rb") as stream:
            for line in stream:
                if query.max_scanned_rows and rows >= query.max_scanned_rows:
                    truncated_by_rows = True
                    break
                rows += 1
                uncompressed_bytes += len(line)
                try:
                    record = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if not isinstance(record, Mapping):
                    continue
                parsed_rows += 1
                try:
                    event_time = _query_datetime(str(record.get("timestamp", "")))
                except ValueError:
                    continue
                if event_time < start or event_time > end:
                    continue
                matched, parsed, matched_fields = _field_query_match(record, query)
                if not matched:
                    continue
                observation_ref = dedale_observation_ref(record)
                if observation_ref in excluded:
                    continue
                matched_rows += 1
                semantic_digest = hashlib.sha256(
                    json.dumps(
                        {
                            "timestamp": record.get("timestamp"),
                            "host": record.get("host"),
                            "event_id": record.get("event_id"),
                            "summary": record.get("summary"),
                            "parsed": parsed,
                        },
                        ensure_ascii=False,
                        sort_keys=True,
                        default=str,
                    ).encode("utf-8")
                ).hexdigest()
                if semantic_digest in semantic_digests:
                    continue
                semantic_digests.add(semantic_digest)
                details = _sanitize_ground_truth(record.get("details", {}))
                if not isinstance(details, dict):
                    details = {"raw_value": details}
                details["parsed_fields"] = parsed
                details["query_matches"] = matched_fields
                records.append(
                    {
                        "observation_ref": observation_ref,
                        "timestamp": str(record.get("timestamp", "")),
                        "host": str(record.get("host", "")),
                        "event_id": str(record.get("event_id", "event")),
                        "summary": str(record.get("summary", "")),
                        "details": details,
                        "source": _public_source(record.get("source", {})),
                        "layer": "ObservedFact",
                    }
                )
                if len(records) >= query.max_results:
                    break
        compressed_bytes += size
        files += 1
        if len(records) >= query.max_results or truncated_by_rows:
            break
    elapsed = time.perf_counter() - started
    metrics = {
        "contract_version": "dedale-field-query.v1",
        "sources": sorted(
            "system_endpoint_events" if item == "system_logs_labels" else item
            for item in source_set
        ),
        "candidate_partitions": len(candidates),
        "files_scanned": files,
        "rows_scanned": rows,
        "rows_parsed": parsed_rows,
        "rows_matched_before_deduplication": matched_rows,
        "records_returned": len(records),
        "compressed_bytes_scanned": compressed_bytes,
        "uncompressed_bytes_scanned": uncompressed_bytes,
        "elapsed_ms": round(elapsed * 1000, 3),
        "compressed_mib_per_second": round(
            compressed_bytes / 1024 / 1024 / elapsed if elapsed else 0.0, 3
        ),
        "scan_limit_bytes": query.max_compressed_bytes,
        "truncated": (
            truncated_by_bytes or truncated_by_rows or len(records) >= query.max_results
        ),
        "row_limit": query.max_scanned_rows,
        "filters": {
            "start": query.start,
            "end": query.end,
            "hosts": list(query.hosts),
            "ips": list(query.ips),
            "processes": list(query.processes),
            "usernames": list(query.usernames),
            "event_types": list(query.event_types),
            "text_terms": list(query.text_terms),
        },
    }
    return records, metrics
