"""Candidate assets use hard validation and current-only compare-and-swap."""

import os

import psycopg
import pytest

from invst.adapters.postgres import PostgresCanonicalRepository, apply_migrations
from invst.application.governance import CandidateOnboardingService
from invst.application.ids import new_uuid7
from invst.contracts.skills import CapabilityAdaptationOutput
from invst.domain.failure import DomainFailure
from invst.testing.system import create_test_system


def adaptation(snapshot_id, *, base_digest=None, note: str = "initial"):
    return CapabilityAdaptationOutput.model_validate(
        {
            "capability_snapshot_ref": snapshot_id,
            "base_candidate_digest": base_digest,
            "capability_interpretations": [
                {
                    "capability_ref": "unknown.read_events",
                    "read_only_assessment": "DECLARED_READ_ONLY",
                    "semantic_summary": "Read security events",
                    "supported_evidence_types": ["NETWORK_EVENT"],
                    "metadata_evidence_refs": ["schema:tool"],
                }
            ],
            "field_semantics": [
                {
                    "source_schema_path": "$.events[*].host",
                    "canonical_concept": "ASSET_ID",
                    "value_type": "STRING",
                    "entity_role": "HOST",
                    "time_semantics": "NONE",
                    "metadata_evidence_refs": ["schema:host"],
                    "confidence": "HIGH",
                    "review_note": note,
                }
            ],
            "query_recipes": [
                {
                    "recipe_ref": "recipe:read-events",
                    "tool_ref": "unknown.read_events",
                    "fills_gap_types": ["NETWORK_CONNECTION"],
                    "required_intent_fields": ["target_entities", "time_semantics"],
                    "parameter_bindings": [
                        {
                            "intent_path": "$.target_entities[*].canonical_value",
                            "tool_input_path": "$.host_ids",
                            "transform": "ARRAY",
                        }
                    ],
                    "fixed_constraints": {"read_only": True},
                    "result_schema_paths": ["$.events[*]"],
                    "expected_evidence_types": ["NETWORK_EVENT"],
                }
            ],
            "strategy_draft": {
                "entry_path_requirements": ["NETWORK_CONNECTION"],
                "identity_constraints": ["Exact host identity"],
                "time_constraints": ["Within case range"],
                "allowed_observed_relation_types": ["COMMUNICATED_WITH"],
            },
            "recommended_action": "SAVE_CANDIDATE",
        }
    )


def test_candidate_cas_keeps_only_current_content_and_digest_audit(system) -> None:
    service = CandidateOnboardingService(system.repository)
    first = service.put_candidate(
        deployment_id=system.fixture.deployment_id,
        data_source_instance_id=system.fixture.data_source_instance_id,
        invocation_id=new_uuid7(),
        output=adaptation(system.fixture.capability_snapshot_id),
        readonly_capabilities=frozenset({"unknown.read_events"}),
    )
    second = service.put_candidate(
        deployment_id=system.fixture.deployment_id,
        data_source_instance_id=system.fixture.data_source_instance_id,
        invocation_id=new_uuid7(),
        output=adaptation(
            system.fixture.capability_snapshot_id,
            base_digest=first.content_digest,
            note="revised",
        ),
        readonly_capabilities=frozenset({"unknown.read_events"}),
    )

    assert second.candidate_id == first.candidate_id
    assert second.content_digest != first.content_digest
    rows = system.repository.rows("invst_asset.candidate_working_copy")
    assert len(rows) == 1
    assert "revised" in str(rows[0]["adapter_json"])
    audit = system.repository.rows("invst_audit.candidate_digest_change")
    assert len(audit) == 2
    assert all("adapter_json" not in row for row in audit)

    with pytest.raises(DomainFailure, match="CANDIDATE_CONFLICT"):
        service.put_candidate(
            deployment_id=system.fixture.deployment_id,
            data_source_instance_id=system.fixture.data_source_instance_id,
            invocation_id=new_uuid7(),
            output=adaptation(
                system.fixture.capability_snapshot_id,
                base_digest=first.content_digest,
                note="stale writer",
            ),
            readonly_capabilities=frozenset({"unknown.read_events"}),
        )


def test_candidate_rejects_unproven_write_capability(system) -> None:
    service = CandidateOnboardingService(system.repository)
    with pytest.raises(DomainFailure, match="READ_ONLY_NOT_PROVABLE"):
        service.put_candidate(
            deployment_id=system.fixture.deployment_id,
            data_source_instance_id=system.fixture.data_source_instance_id,
            invocation_id=new_uuid7(),
            output=adaptation(system.fixture.capability_snapshot_id),
            readonly_capabilities=frozenset(),
        )


def test_postgres_candidate_cas_when_configured() -> None:
    dsn = os.getenv("INVST_TEST_POSTGRES_DSN")
    if not dsn:
        pytest.skip("INVST_TEST_POSTGRES_DSN is not configured")
    with psycopg.connect(dsn, autocommit=True) as connection:
        for schema in (
            "invst_governance",
            "invst_projection",
            "invst_query",
            "invst_agent",
            "invst_asset",
            "invst_audit",
            "invst_core",
        ):
            connection.execute(f"DROP SCHEMA IF EXISTS {schema} CASCADE")
    apply_migrations(dsn)
    system = create_test_system(PostgresCanonicalRepository(dsn))
    service = CandidateOnboardingService(system.repository)
    candidate = service.put_candidate(
        deployment_id=system.fixture.deployment_id,
        data_source_instance_id=system.fixture.data_source_instance_id,
        invocation_id=new_uuid7(),
        output=adaptation(system.fixture.capability_snapshot_id),
        readonly_capabilities=frozenset({"unknown.read_events"}),
    )

    assert candidate.status == "ACTIVE"
    assert system.repository.count("invst_asset.candidate_working_copy") == 1
    assert system.repository.count("invst_audit.candidate_digest_change") == 1
