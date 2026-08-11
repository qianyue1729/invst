"""Deterministic raw-binding validation and evidence-layer separation."""

import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from uuid import UUID

from invst.application.ids import canonical_digest, new_uuid7
from invst.contracts.skills.evidence import EvidenceReviewOutput, RawBinding

SAFE_FIELD_PATH = re.compile(r"^\$\.[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)*$")


@dataclass(frozen=True, slots=True)
class AdmissionAuditRef:
    model_invocation_id: UUID
    model_provider: str
    model_id: str
    prompt_bundle_version: str
    output_schema: str
    input_tokens: int
    output_tokens: int


@dataclass(frozen=True, slots=True)
class AdmittedObservation:
    fact_id: UUID
    candidate_ref: str
    fact_type: str
    event_time: datetime
    receipt_ids: tuple[UUID, ...]
    audit: AdmissionAuditRef


@dataclass(frozen=True, slots=True)
class AdmissionRejection:
    candidate_ref: str
    code: str


@dataclass(frozen=True, slots=True)
class AdmissionResult:
    observed_facts: tuple[AdmittedObservation, ...]
    external_claim_count: int
    hypothesis_count: int
    rejections: tuple[AdmissionRejection, ...]


class EvidenceAdmission:
    def admit(
        self,
        *,
        output: EvidenceReviewOutput,
        raw_records: Mapping[UUID, Mapping[str, Mapping[str, Any]]],
        allowed_receipt_ids: frozenset[UUID],
        allowed_time_start: datetime,
        allowed_time_end: datetime,
        audit: AdmissionAuditRef,
    ) -> AdmissionResult:
        facts: list[AdmittedObservation] = []
        rejections: list[AdmissionRejection] = []
        for candidate in output.observation_candidates:
            try:
                bindings = [candidate.event_time_binding]
                bindings.extend(
                    binding for entity in candidate.entities for binding in entity.bindings
                )
                bindings.extend(
                    binding for attribute in candidate.attributes for binding in attribute.bindings
                )
                bindings.extend(
                    binding
                    for relation in candidate.observed_relations
                    for binding in relation.bindings
                )
                for binding in bindings:
                    self._validate_binding(
                        binding,
                        raw_records=raw_records,
                        allowed_receipt_ids=allowed_receipt_ids,
                    )
                event_time = datetime.fromisoformat(candidate.event_time.replace("Z", "+00:00"))
                if not allowed_time_start <= event_time <= allowed_time_end:
                    raise ValueError("EVENT_TIME_OUT_OF_SCOPE")
                facts.append(
                    AdmittedObservation(
                        fact_id=new_uuid7(),
                        candidate_ref=candidate.candidate_ref,
                        fact_type=candidate.fact_type.value,
                        event_time=event_time,
                        receipt_ids=tuple(
                            dict.fromkeys(binding.receipt_id for binding in bindings)
                        ),
                        audit=audit,
                    )
                )
            except (KeyError, ValueError) as error:
                rejections.append(
                    AdmissionRejection(
                        candidate_ref=candidate.candidate_ref,
                        code=str(error).strip("'"),
                    )
                )
        return AdmissionResult(
            observed_facts=tuple(facts),
            external_claim_count=len(output.external_claim_candidates),
            hypothesis_count=len(output.semantic_inferences),
            rejections=tuple(rejections),
        )

    def _validate_binding(
        self,
        binding: RawBinding,
        *,
        raw_records: Mapping[UUID, Mapping[str, Mapping[str, Any]]],
        allowed_receipt_ids: frozenset[UUID],
    ) -> None:
        if binding.receipt_id not in allowed_receipt_ids:
            raise ValueError("RECEIPT_OUT_OF_SCOPE")
        if not SAFE_FIELD_PATH.fullmatch(binding.field_path):
            raise ValueError("UNSAFE_FIELD_PATH")
        record = raw_records[binding.receipt_id][binding.record_selector]
        value: Any = record
        for component in binding.field_path[2:].split("."):
            if not isinstance(value, Mapping) or component not in value:
                raise ValueError("FIELD_PATH_NOT_FOUND")
            value = value[component]
        if canonical_digest(value) != binding.raw_value_digest:
            raise ValueError("RAW_DIGEST_MISMATCH")
