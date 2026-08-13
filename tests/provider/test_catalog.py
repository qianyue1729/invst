from __future__ import annotations

import json

from invst.application.ids import canonical_digest
from invst.providers.dedale import DedaleProvider


def _normalized_keys(value: object) -> set[str]:
    if isinstance(value, dict):
        return {
            "".join(character.lower() for character in str(key) if character.isalnum())
            for key in value
        } | set().union(*(_normalized_keys(item) for item in value.values()))
    if isinstance(value, list):
        return set().union(*(_normalized_keys(item) for item in value))
    return set()


def test_catalog_alert_is_built_from_a_real_public_record_without_answers(
    provider: DedaleProvider,
) -> None:
    catalog = provider.read_catalog()
    descriptor = catalog.alerts[0]

    assert descriptor.external_claim.occurred_at is not None
    assert descriptor.external_claim.occurred_at.isoformat() == "2025-01-10T10:00:00+00:00"
    assert "Suspicious inbound connection" in descriptor.external_claim.summary
    assert {item.canonical_value for item in descriptor.initial_entities} >= {
        "10.0.0.5",
        "10.0.0.8",
    }
    payload = descriptor.model_dump(mode="json")
    serialized = json.dumps(payload, ensure_ascii=False).casefold()
    assert "observationref" not in _normalized_keys(payload)
    assert "expectedpath" not in _normalized_keys(payload)
    assert "ssh_answer" not in serialized
    assert "scpanswer" not in serialized
    assert "hidden-alert" not in serialized

    baseline_payload = catalog.baseline.model_dump(mode="json")
    assert "hidden" not in json.dumps(baseline_payload).casefold()
    assert all("round" not in value for value in baseline_payload["query_capability_refs"])
    assert descriptor.descriptor_digest == canonical_digest(
        descriptor.model_dump(mode="json", exclude={"descriptor_digest"})
    )
    assert catalog.baseline.content_digest == canonical_digest(
        catalog.baseline.model_dump(mode="json", exclude={"content_digest"})
    )


def test_catalog_is_deterministic_for_the_same_physical_partitions(
    provider: DedaleProvider,
) -> None:
    first = provider.read_catalog()
    second = provider.read_catalog()

    assert first == second
    assert first.baseline.catalog_digest == second.baseline.catalog_digest
    assert first.alerts[0].descriptor_digest == second.alerts[0].descriptor_digest
