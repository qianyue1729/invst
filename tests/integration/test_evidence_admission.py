"""FR-10/11: only precisely bound raw values become ObservedFact."""

from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from pydantic import ValidationError

from invst.application.evidence import AdmissionAuditRef, EvidenceAdmission
from invst.application.ids import canonical_digest
from invst.contracts.skills import EvidenceReviewOutput


def output_for(receipt_id: object, digest: str) -> EvidenceReviewOutput:
    return EvidenceReviewOutput.model_validate(
        {
            "receipt_refs": [receipt_id],
            "observation_candidates": [
                {
                    "candidate_ref": "candidate-1",
                    "fact_type": "NETWORK_EVENT",
                    "event_time": "2026-08-11T00:10:00Z",
                    "event_time_binding": {
                        "receipt_id": receipt_id,
                        "record_selector": "record:0",
                        "field_path": "$.timestamp",
                        "raw_value_digest": digest,
                    },
                    "entities": [
                        {
                            "role": "SOURCE",
                            "entity_type": "IP",
                            "canonical_value": "203.0.113.9",
                            "bindings": [
                                {
                                    "receipt_id": receipt_id,
                                    "record_selector": "record:0",
                                    "field_path": "$.source",
                                    "raw_value_digest": canonical_digest("203.0.113.9"),
                                }
                            ],
                        },
                        {
                            "role": "DESTINATION",
                            "entity_type": "HOST",
                            "canonical_value": "host-a",
                            "bindings": [
                                {
                                    "receipt_id": receipt_id,
                                    "record_selector": "record:0",
                                    "field_path": "$.destination",
                                    "raw_value_digest": canonical_digest("host-a"),
                                }
                            ],
                        },
                    ],
                    "attributes": [],
                    "observed_relations": [
                        {
                            "relation_type": "COMMUNICATED_WITH",
                            "from_entity_index": 0,
                            "to_entity_index": 1,
                            "relation_basis": "DIRECT_RECORD",
                            "bindings": [
                                {
                                    "receipt_id": receipt_id,
                                    "record_selector": "record:0",
                                    "field_path": "$.activity",
                                    "raw_value_digest": canonical_digest("network_connection"),
                                }
                            ],
                        }
                    ],
                    "candidate_asset_source": {
                        "mode": "APPROVED",
                        "asset_ref": "asset-v1",
                        "digest_or_version": "1",
                    },
                    "normalization_note": "direct record relation",
                }
            ],
            "external_claim_candidates": [
                {
                    "claim_type": "PLATFORM_VERDICT",
                    "value": "malicious",
                    "binding": {
                        "receipt_id": receipt_id,
                        "record_selector": "record:0",
                        "field_path": "$.verdict",
                        "raw_value_digest": canonical_digest("malicious"),
                    },
                }
            ],
            "semantic_inferences": [
                {
                    "inference_type": "POSSIBLE_CAUSAL_LINK",
                    "statement": "This might be initial access",
                    "supporting_raw_bindings": [],
                    "suggested_gap": "verify delivery relation",
                    "confidence": "LOW",
                }
            ],
            "coverage": {"reviewed_record_selectors": ["record:0"], "skipped": []},
        }
    )


def audit() -> AdmissionAuditRef:
    return AdmissionAuditRef(
        model_invocation_id=uuid4(),
        model_provider="fake",
        model_id="deterministic",
        prompt_bundle_version="prompt-bundle.v1",
        output_schema="evidence-review-output.v1",
        input_tokens=100,
        output_tokens=50,
    )


def test_valid_raw_bindings_admit_fact_and_keep_claim_inference_separate() -> None:
    receipt_id = uuid4()
    record = {
        "timestamp": "2026-08-11T00:10:00Z",
        "source": "203.0.113.9",
        "destination": "host-a",
        "activity": "network_connection",
        "verdict": "malicious",
    }
    result = EvidenceAdmission().admit(
        output=output_for(receipt_id, canonical_digest(record["timestamp"])),
        raw_records={receipt_id: {"record:0": record}},
        allowed_receipt_ids=frozenset({receipt_id}),
        allowed_time_start=datetime(2026, 8, 11, tzinfo=UTC),
        allowed_time_end=datetime(2026, 8, 11, tzinfo=UTC) + timedelta(hours=1),
        audit=audit(),
    )
    assert len(result.observed_facts) == 1
    assert result.external_claim_count == 1
    assert result.hypothesis_count == 1
    assert result.observed_facts[0].audit.output_schema == "evidence-review-output.v1"


def test_forged_digest_rejects_candidate_without_partial_fact() -> None:
    receipt_id = uuid4()
    record = {
        "timestamp": "2026-08-11T00:10:00Z",
        "source": "203.0.113.9",
        "destination": "host-a",
        "activity": "network_connection",
    }
    result = EvidenceAdmission().admit(
        output=output_for(receipt_id, "0" * 64),
        raw_records={receipt_id: {"record:0": record}},
        allowed_receipt_ids=frozenset({receipt_id}),
        allowed_time_start=datetime(2026, 8, 11, tzinfo=UTC),
        allowed_time_end=datetime(2026, 8, 11, tzinfo=UTC) + timedelta(hours=1),
        audit=audit(),
    )
    assert result.observed_facts == ()
    assert result.rejections[0].code == "RAW_DIGEST_MISMATCH"


def test_causal_relation_is_not_in_observed_relation_enum() -> None:
    receipt_id = uuid4()
    payload = output_for(receipt_id, "0" * 64).model_dump(mode="json")
    payload["observation_candidates"][0]["observed_relations"][0]["relation_type"] = "CAUSES"
    with pytest.raises(ValidationError):
        EvidenceReviewOutput.model_validate(payload)
