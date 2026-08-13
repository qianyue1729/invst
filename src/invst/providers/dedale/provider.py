"""Frozen-plan DEDALE Provider backed by physical gzip-JSONL partitions.

This module is deliberately independent from :mod:`invst.demo.dataset`.  The latter owns
post-run evaluation fixtures; importing it here would make scoring truth reachable from the
runtime query plane.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import NAMESPACE_URL, UUID, uuid5

from pydantic import JsonValue, ValidationError

from invst.application.ids import canonical_digest
from invst.contracts import (
    FrozenProviderQueryPlan,
    ProviderAlertDescriptor,
    ProviderBaselineVersion,
)
from invst.demo.dedale import (
    DEDALE_DOI,
    DEDALE_SCENARIO_ID,
    DedaleDatasetError,
    DedaleFieldQuery,
    load_partition_manifest,
    parse_dedale_fields,
    query_dedale_partitions,
)
from invst.workers.query import QueryExecutionResult

_PHYSICAL_TO_PUBLIC_SOURCE = {"system_logs_labels": "system_endpoint_events"}
_PUBLIC_TO_PHYSICAL_SOURCE = {
    public: physical for physical, public in _PHYSICAL_TO_PUBLIC_SOURCE.items()
}
_DEFAULT_SOURCES = (
    "cicflowmeter_orange_servers",
    "zeek_orange_dmz",
    "cicflowmeter_orange_dmz",
    "system_logs_syslog",
    "suricata_alerts",
    "userbehaviour_logs",
    "system_logs_labels",
)
_DEFAULT_FIELDS = (
    "timestamp",
    "host",
    "ip",
    "process",
    "username",
    "event_type",
    "event_id",
    "summary",
    "source",
    "details",
    "layer",
)
_ARGUMENT_FIELDS = {
    "hosts": "host",
    "ips": "ip",
    "processes": "process",
    "usernames": "username",
    "event_types": "event_type",
    "text_terms": "summary",
}
_ALLOWED_ARGUMENTS = frozenset({"sources", *_ARGUMENT_FIELDS})
_FORBIDDEN_QUERY_KEY_TOKENS = frozenset(
    {
        "curatedfrontier",
        "datasetround",
        "evidenceround",
        "expectedobservationref",
        "expectedpath",
        "fallbackquery",
        "groundtruth",
        "hiddenpath",
        "observationref",
        "offlinefallback",
        "precompiledplan",
        "precompiledquery",
        "precomputedquery",
        "querytemplate",
        "sshanswer",
        "scpanswer",
    }
)


def _normalized_key(value: object) -> str:
    return "".join(character.lower() for character in str(value) if character.isalnum())


def _parse_datetime(value: str | datetime, *, field: str) -> datetime:
    if isinstance(value, datetime):
        parsed = value
    else:
        try:
            parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        except ValueError as error:
            raise PermissionError(f"invalid Provider {field} timestamp") from error
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise PermissionError(f"Provider {field} timestamp must include a timezone")
    return parsed.astimezone(UTC)


def _public_source(source: str) -> str:
    return _PHYSICAL_TO_PUBLIC_SOURCE.get(source, source)


def _physical_source(source: str) -> str:
    return _PUBLIC_TO_PHYSICAL_SOURCE.get(source, source)


def _uuid(kind: str, value: str) -> UUID:
    return uuid5(NAMESPACE_URL, f"invst:{DEDALE_SCENARIO_ID}:{kind}:{value}")


def _reject_forbidden_query_values(value: object, *, path: str) -> None:
    if isinstance(value, Mapping):
        for key, nested in value.items():
            normalized = _normalized_key(key)
            if any(token in normalized for token in _FORBIDDEN_QUERY_KEY_TOKENS):
                raise PermissionError(
                    f"Provider query contains forbidden answer hint at {path}.{key}"
                )
            _reject_forbidden_query_values(nested, path=f"{path}.{key}")
    elif isinstance(value, Sequence) and not isinstance(value, (str, bytes, bytearray)):
        for index, nested in enumerate(value):
            _reject_forbidden_query_values(nested, path=f"{path}[{index}]")


@dataclass(frozen=True, slots=True)
class DedaleProviderSettings:
    """Immutable deployment authority for one DEDALE Provider baseline."""

    provider_baseline_ref: str = "provider:dedale:v1"
    provider_id: str = "dedale-local"
    dataset_version: str = DEDALE_DOI
    catalog_version: str = "dedale-alert-catalog-v1"
    query_contract_version: str = "dedale-field-query.v1"
    scope_semantics_version: str = "dedale-scope-v1"
    capability_ref: str = "dedale.search"
    read_only_declaration_ref: str = "capability:dedale.search:readonly"
    result_schema_ref: str = "schema:dedale-runtime-record-v1"
    alert_source: str = "suricata_alerts"
    alert_window_start: str = "2025-01-10T11:30:26Z"
    alert_window_end: str = "2025-01-10T11:30:27Z"
    allowed_time_start: str = "2025-01-10T11:30:00Z"
    allowed_time_end: str = "2025-01-10T11:45:00Z"
    allowed_sources: tuple[str, ...] = _DEFAULT_SOURCES
    allowed_fields: tuple[str, ...] = _DEFAULT_FIELDS
    max_calls: int = 1
    max_rows: int = 500_000
    max_bytes: int = 256 * 1024 * 1024
    max_cost_units: int = 32
    max_results: int = 100

    def __post_init__(self) -> None:
        alert_start = _parse_datetime(self.alert_window_start, field="alert-window start")
        alert_end = _parse_datetime(self.alert_window_end, field="alert-window end")
        allowed_start = _parse_datetime(self.allowed_time_start, field="allowed-time start")
        allowed_end = _parse_datetime(self.allowed_time_end, field="allowed-time end")
        if alert_end < alert_start:
            raise ValueError("DEDALE alert window end precedes start")
        if allowed_end < allowed_start:
            raise ValueError("DEDALE allowed time end precedes start")
        if alert_start < allowed_start or alert_end > allowed_end:
            raise ValueError("DEDALE alert window falls outside allowed time")
        if self.alert_source not in self.allowed_sources:
            raise ValueError("DEDALE alert source is not in the allowed source set")
        if self.alert_source == "system_logs_labels":
            raise ValueError("DEDALE catalog alerts cannot originate from label-selected records")
        if not self.allowed_sources or len(set(self.allowed_sources)) != len(self.allowed_sources):
            raise ValueError("DEDALE allowed sources must be non-empty and unique")
        if not self.allowed_fields or len(set(self.allowed_fields)) != len(self.allowed_fields):
            raise ValueError("DEDALE allowed fields must be non-empty and unique")
        limits = (
            self.max_calls,
            self.max_rows,
            self.max_bytes,
            self.max_cost_units,
            self.max_results,
        )
        if any(value < 1 for value in limits):
            raise ValueError("DEDALE Provider limits must all be positive")


@dataclass(frozen=True, slots=True)
class DedaleProviderCatalog:
    baseline: ProviderBaselineVersion
    alerts: tuple[ProviderAlertDescriptor, ...]


def authorized_scope_digest(descriptor: ProviderAlertDescriptor) -> str:
    """Digest only the authority-bearing portion of an immutable alert descriptor."""

    return canonical_digest(
        {
            "provider_baseline_ref": descriptor.provider_baseline_ref,
            "alert_ref": descriptor.alert_ref,
            "alert_descriptor_digest": descriptor.descriptor_digest,
            "allowed_time_range": descriptor.allowed_time_range.model_dump(mode="json"),
            "initial_entities": sorted(
                (
                    item.entity_type.value,
                    item.canonical_value,
                    item.source_ref,
                )
                for item in descriptor.initial_entities
            ),
            "allowed_data_source_refs": sorted(
                str(item) for item in descriptor.allowed_data_source_refs
            ),
            "allowed_capability_refs": sorted(descriptor.allowed_capability_refs),
            "allowed_fields": sorted(descriptor.allowed_fields),
        }
    )


class DedaleProvider:
    """Execute strictly bounded, read-only DEDALE queries from frozen plans only."""

    def __init__(
        self, root: Path, *, settings: DedaleProviderSettings | None = None
    ) -> None:
        self._root = root.resolve()
        self._settings = settings or DedaleProviderSettings()
        self._catalog: DedaleProviderCatalog | None = None
        self._scan_history: list[dict[str, JsonValue]] = []
        self._schema_fingerprint = canonical_digest(
            {
                "query_contract_version": self._settings.query_contract_version,
                "arguments": sorted(_ALLOWED_ARGUMENTS),
                "fields": sorted(self._settings.allowed_fields),
                "result_schema_ref": self._settings.result_schema_ref,
            }
        )

    @property
    def capability_ref(self) -> str:
        return self._settings.capability_ref

    @property
    def read_only_declaration_ref(self) -> str:
        return self._settings.read_only_declaration_ref

    @property
    def result_schema_ref(self) -> str:
        return self._settings.result_schema_ref

    @property
    def schema_fingerprint(self) -> str:
        return self._schema_fingerprint

    @property
    def baseline(self) -> ProviderBaselineVersion:
        return self.read_catalog().baseline

    @property
    def authorized_scope_digest(self) -> str:
        return authorized_scope_digest(self.read_catalog().alerts[0])

    @property
    def scan_history(self) -> tuple[dict[str, JsonValue], ...]:
        return tuple(dict(item) for item in self._scan_history)

    def read_catalog(self) -> DedaleProviderCatalog:
        if self._catalog is None:
            self._catalog = self._build_catalog()
        return self._catalog

    def _build_catalog(self) -> DedaleProviderCatalog:
        manifest = load_partition_manifest(self._root)
        available_sources = set(manifest["rows_by_source"])
        missing_sources = set(self._settings.allowed_sources) - available_sources
        if missing_sources:
            raise DedaleDatasetError(
                f"DEDALE Provider baseline sources are unavailable: {sorted(missing_sources)}"
            )
        records, _metrics = query_dedale_partitions(
            self._root,
            DedaleFieldQuery(
                sources=(self._settings.alert_source,),
                start=self._settings.alert_window_start,
                end=self._settings.alert_window_end,
                max_results=1,
                max_compressed_bytes=self._settings.max_bytes,
                max_scanned_rows=self._settings.max_rows,
            ),
        )
        if not records:
            raise DedaleDatasetError("DEDALE Provider alert window contains no public alert record")
        descriptor = self._descriptor_from_record(records[0])
        descriptor_json = descriptor.model_dump(mode="json")
        baseline_payload: dict[str, Any] = {
            "provider_baseline_ref": self._settings.provider_baseline_ref,
            "provider_id": self._settings.provider_id,
            "dataset_id": DEDALE_SCENARIO_ID,
            "dataset_version": self._settings.dataset_version,
            "catalog_version": self._settings.catalog_version,
            "query_contract_version": self._settings.query_contract_version,
            "catalog_digest": canonical_digest([descriptor_json]),
            "capability_snapshot_ref": _uuid(
                "capability-snapshot",
                f"{self._settings.catalog_version}:{self._schema_fingerprint}",
            ),
            "query_capability_refs": [self._settings.capability_ref],
            "scope_semantics_version": self._settings.scope_semantics_version,
            "provenance_refs": [
                "dataset:dedale:doi:10.57745/Y5JLDG",
                "dataset:dedale:partition-manifest:v1",
            ],
            "read_only": True,
            "status": "DEPLOYED",
        }
        baseline_payload["content_digest"] = "0" * 64
        baseline_draft = ProviderBaselineVersion.model_validate(baseline_payload)
        baseline = baseline_draft.model_copy(
            update={
                "content_digest": canonical_digest(
                    baseline_draft.model_dump(
                        mode="json", exclude={"content_digest"}
                    )
                )
            }
        )
        return DedaleProviderCatalog(baseline=baseline, alerts=(descriptor,))

    def _descriptor_from_record(self, record: Mapping[str, Any]) -> ProviderAlertDescriptor:
        source = record.get("source", {})
        source_name = (
            str(source.get("source", "")) if isinstance(source, Mapping) else ""
        )
        if source_name != _public_source(self._settings.alert_source):
            raise DedaleDatasetError("DEDALE catalog record did not come from the alert source")
        identity_digest = canonical_digest(
            {
                "timestamp": record.get("timestamp"),
                "host": record.get("host"),
                "event_id": record.get("event_id"),
                "summary": record.get("summary"),
                "source": source_name,
            }
        )
        claim_ref = f"claim:dedale:{identity_digest[:24]}"
        parsed = parse_dedale_fields(record)
        entities: list[dict[str, str]] = []
        seen: set[tuple[str, str]] = set()

        def add(entity_type: str, value: object) -> None:
            text = str(value).strip()
            key = (entity_type, text.casefold())
            if text and key not in seen and len(entities) < 100:
                seen.add(key)
                entities.append(
                    {
                        "entity_type": entity_type,
                        "canonical_value": text,
                        "source_ref": claim_ref,
                    }
                )

        host = str(record.get("host", "")).strip()
        add("IP" if re.fullmatch(r"(?:\d{1,3}\.){3}\d{1,3}", host) else "HOST", host)
        for value in parsed["ips"]:
            add("IP", value)
        for value in parsed["usernames"]:
            add("ACCOUNT", value)
        if not entities:
            raise DedaleDatasetError("DEDALE public alert record has no initial entity")
        details = record.get("details", {})
        severity_value = details.get("severity") if isinstance(details, Mapping) else None
        try:
            numeric_severity = int(str(severity_value))
        except (TypeError, ValueError):
            numeric_severity = 3
        if numeric_severity <= 1:
            severity = "CRITICAL"
        elif numeric_severity == 2:
            severity = "HIGH"
        else:
            severity = "MEDIUM"
        occurred_at = _parse_datetime(str(record.get("timestamp", "")), field="alert")
        summary = str(record.get("summary", "DEDALE security alert"))[:2048]
        title = f"DEDALE {record.get('event_id', 'security')} alert on {host}"[:2048]
        descriptor_payload: dict[str, Any] = {
            "provider_baseline_ref": self._settings.provider_baseline_ref,
            "alert_ref": f"alert:dedale:{identity_digest[:24]}",
            "alert_version": "1",
            "source_instance_ref": _uuid("alert-source", identity_digest),
            "status": "NEW",
            "severity": severity,
            "external_claim": {
                "claim_ref": claim_ref,
                "claim_type": "SECURITY_ALERT",
                "title": title,
                "summary": summary,
                "occurred_at": occurred_at,
                "attributes": {
                    "dataset": DEDALE_SCENARIO_ID,
                    "provider_source": source_name,
                    "sensor_host": host,
                    "event_type": str(record.get("event_id", "event")),
                },
            },
            "allowed_time_range": {
                "start": _parse_datetime(
                    self._settings.allowed_time_start, field="allowed-time start"
                ),
                "end": _parse_datetime(
                    self._settings.allowed_time_end, field="allowed-time end"
                ),
            },
            "initial_entities": entities,
            "allowed_data_source_refs": [
                _uuid("data-source", _public_source(item))
                for item in self._settings.allowed_sources
            ],
            "allowed_capability_refs": [self._settings.capability_ref],
            "allowed_fields": list(self._settings.allowed_fields),
            "known_coverage_limits": [
                "Queries are limited to the pinned local gzip-JSONL partitions.",
                "The configured time, field, source, result, and scan budgets are hard bounds.",
            ],
        }
        descriptor_payload["descriptor_digest"] = "0" * 64
        descriptor_draft = ProviderAlertDescriptor.model_validate(descriptor_payload)
        return descriptor_draft.model_copy(
            update={
                "descriptor_digest": canonical_digest(
                    descriptor_draft.model_dump(
                        mode="json", exclude={"descriptor_digest"}
                    )
                )
            }
        )

    def execute(self, query_plan: FrozenProviderQueryPlan) -> QueryExecutionResult:
        if not isinstance(query_plan, FrozenProviderQueryPlan):
            raise TypeError("DEDALE Provider requires a FrozenProviderQueryPlan instance")
        try:
            query_plan = FrozenProviderQueryPlan.model_validate(
                query_plan.model_dump(mode="json")
            )
        except ValidationError as error:
            raise PermissionError(
                "DEDALE Provider rejected an invalid frozen query contract"
            ) from error
        self._validate_plan(query_plan)
        arguments = query_plan.arguments

        def values(name: str) -> tuple[str, ...]:
            raw = arguments.get(name, [])
            if not isinstance(raw, list):
                raise PermissionError(f"Provider query argument {name} must be a list")
            return tuple(str(item).strip() for item in raw if str(item).strip())

        public_sources = values("sources")
        physical_sources = tuple(_physical_source(item) for item in public_sources)
        scope = query_plan.collection_scope
        query = DedaleFieldQuery(
            sources=physical_sources,
            start=scope.start,
            end=scope.end,
            hosts=values("hosts"),
            ips=values("ips"),
            processes=values("processes"),
            usernames=values("usernames"),
            event_types=values("event_types"),
            text_terms=values("text_terms"),
            partition_hosts=values("hosts"),
            max_results=scope.max_results,
            max_compressed_bytes=query_plan.estimated_usage.bytes,
            max_scanned_rows=query_plan.estimated_usage.rows,
        )
        try:
            records, metrics = query_dedale_partitions(self._root, query)
        except DedaleDatasetError as error:
            raise PermissionError(
                "Provider partition read-only scope validation failed"
            ) from error
        history: dict[str, JsonValue] = {
            "plan_id": str(query_plan.plan_id),
            "alert_ref": query_plan.alert_ref,
            "sources": list(public_sources),
            "files_scanned": int(metrics["files_scanned"]),
            "rows_scanned": int(metrics["rows_scanned"]),
            "compressed_bytes_scanned": int(metrics["compressed_bytes_scanned"]),
            "records_returned": int(metrics["records_returned"]),
            "truncated": bool(metrics["truncated"]),
        }
        self._scan_history.append(history)
        for record in records:
            details = record.get("details", {})
            if not isinstance(details, dict):
                details = {"raw_value": details}
            record["details"] = {**details, "query_execution": metrics}
        scanned_bytes = int(metrics["compressed_bytes_scanned"])
        actual_cost_units = max(1, (scanned_bytes + 8_388_607) // 8_388_608)
        if actual_cost_units > query_plan.estimated_usage.cost_units:
            raise PermissionError("Provider actual cost exceeds the frozen query budget")
        return QueryExecutionResult(
            records=records,
            actual_cost_units=actual_cost_units,
            scanned_rows=int(metrics["rows_scanned"]),
            scanned_bytes=scanned_bytes,
        )

    def _validate_plan(self, plan: FrozenProviderQueryPlan) -> None:
        catalog = self.read_catalog()
        descriptor = catalog.alerts[0]
        payload_without_digest = plan.model_dump(mode="json", exclude={"plan_digest"})
        if canonical_digest(payload_without_digest) != plan.plan_digest:
            raise PermissionError("Provider plan digest does not match frozen content")
        _reject_forbidden_query_values(plan.arguments, path="arguments")
        if plan.provider_baseline_ref != catalog.baseline.provider_baseline_ref:
            raise PermissionError("Provider baseline does not match the deployed baseline")
        if plan.alert_ref != descriptor.alert_ref:
            raise PermissionError("Provider alert is not authorized by this catalog")
        if plan.alert_descriptor_digest != descriptor.descriptor_digest:
            raise PermissionError("Provider alert descriptor digest does not match")
        if plan.authorized_scope_digest != authorized_scope_digest(descriptor):
            raise PermissionError("Provider scope digest does not match the alert authority")
        if plan.capability_ref != self._settings.capability_ref:
            raise PermissionError("Provider capability is not authorized")
        if plan.schema_fingerprint != self._schema_fingerprint:
            raise PermissionError("Provider query schema fingerprint does not match")
        if (
            plan.read_only_proof.declaration_ref
            != self._settings.read_only_declaration_ref
        ):
            raise PermissionError("Provider read-only declaration does not match")
        if plan.expected_result_contract.schema_ref != self._settings.result_schema_ref or (
            plan.expected_result_contract.record_paths != ["$[*]"]
        ):
            raise PermissionError("Provider result contract is not authorized")

        scope = plan.collection_scope
        start = _parse_datetime(scope.start, field="query start")
        end = _parse_datetime(scope.end, field="query end")
        if end < start:
            raise PermissionError("Provider query time range is inverted")
        if start < descriptor.allowed_time_range.start.astimezone(UTC) or (
            end > descriptor.allowed_time_range.end.astimezone(UTC)
        ):
            raise PermissionError("Provider query time range expands alert authority")
        allowed_fields = set(descriptor.allowed_fields)
        if not scope.fields or not set(scope.fields) <= allowed_fields:
            raise PermissionError("Provider query field scope is not authorized")
        if scope.max_results < 1 or scope.max_results > self._settings.max_results:
            raise PermissionError("Provider query result scope exceeds the configured limit")

        allowed_entities = {
            f"{item.entity_type.value}:{item.canonical_value}".casefold()
            for item in descriptor.initial_entities
        }
        requested_entities = {item.casefold() for item in scope.entities}
        if not requested_entities or not requested_entities <= allowed_entities:
            raise PermissionError("Provider query entity scope expands alert authority")
        entity_values = {
            item.split(":", 1)[1].casefold()
            for item in scope.entities
            if ":" in item and item.split(":", 1)[1]
        }

        unknown_arguments = set(plan.arguments) - _ALLOWED_ARGUMENTS
        if unknown_arguments:
            raise PermissionError(
                f"Provider query contains unsupported fields: {sorted(unknown_arguments)}"
            )
        sources = plan.arguments.get("sources")
        if not isinstance(sources, list) or not sources:
            raise PermissionError("Provider query source list is required")
        requested_sources = {str(item) for item in sources}
        allowed_sources = {_public_source(item) for item in self._settings.allowed_sources}
        if not requested_sources <= allowed_sources:
            raise PermissionError("Provider query source scope is not authorized")
        if "source" not in scope.fields:
            raise PermissionError("Provider source field is absent from query field scope")
        for argument, required_field in _ARGUMENT_FIELDS.items():
            raw_values = plan.arguments.get(argument, [])
            if not isinstance(raw_values, list):
                raise PermissionError(f"Provider query argument {argument} must be a list")
            if len(raw_values) > 100 or any(
                not str(item).strip() or len(str(item)) > 512 for item in raw_values
            ):
                raise PermissionError(f"Provider query argument {argument} is out of bounds")
            if raw_values and required_field not in scope.fields:
                raise PermissionError(
                    f"Provider query field {required_field} is absent from field scope"
                )
            if argument in {"hosts", "ips"} and any(
                str(item).casefold() not in entity_values for item in raw_values
            ):
                raise PermissionError("Provider query entity predicate expands entity scope")

        usage = plan.estimated_usage
        budget_values = (
            (usage.calls, self._settings.max_calls),
            (usage.rows, self._settings.max_rows),
            (usage.bytes, self._settings.max_bytes),
            (usage.cost_units, self._settings.max_cost_units),
        )
        if usage.calls != 1 or any(
            requested < 1 or requested > maximum
            for requested, maximum in budget_values
        ):
            raise PermissionError("Provider query budget exceeds the deployed limits")
        if scope.max_results > usage.rows:
            raise PermissionError("Provider result bound exceeds the frozen row budget")
