"""Human release gates require a detached signature over exact release material."""

import json
from datetime import UTC, datetime
from pathlib import Path

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from invst.application.ids import canonical_digest
from invst.release import verify_gates
from invst.release.approvals import sign_approval, verify_approval


def _keys() -> tuple[bytes, bytes]:
    private = Ed25519PrivateKey.generate()
    return (
        private.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        ),
        private.public_key().public_bytes(
            serialization.Encoding.PEM,
            serialization.PublicFormat.SubjectPublicKeyInfo,
        ),
    )


def test_exact_signed_human_gate_bundle_passes() -> None:
    private, public = _keys()
    gates = ("budget approved", "kms approved")
    bundle = sign_approval(
        subject_digest="a" * 64,
        approved_gates=gates,
        signer_id="release-owner@example.test",
        private_key_pem=private,
        issued_at=datetime(2026, 8, 11, tzinfo=UTC),
    )

    valid, detail = verify_approval(
        bundle=bundle,
        public_key_pem=public,
        expected_subject_digest="a" * 64,
        expected_gates=gates,
    )

    assert valid
    assert "release-owner" in detail


def test_tampered_or_partial_approval_fails_closed() -> None:
    private, public = _keys()
    bundle = sign_approval(
        subject_digest="a" * 64,
        approved_gates=("budget approved",),
        signer_id="release-owner",
        private_key_pem=private,
    )

    valid, detail = verify_approval(
        bundle=bundle,
        public_key_pem=public,
        expected_subject_digest="b" * 64,
        expected_gates=("budget approved", "kms approved"),
    )

    assert not valid
    assert "digest" in detail or "every human gate" in detail


def test_gate_report_derives_release_eligibility_from_verified_signature(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    private, public = _keys()
    material_digest = "f" * 64
    subject_digest = canonical_digest(
        {
            "contract_version": "release-approval-subject.v1",
            "release_material_digest": material_digest,
            "automated_gates": [],
            "human_gates": list(verify_gates.HUMAN_GATES),
        }
    )
    bundle = sign_approval(
        subject_digest=subject_digest,
        approved_gates=verify_gates.HUMAN_GATES,
        signer_id="release-owner",
        private_key_pem=private,
    )
    bundle_path = tmp_path / "approval.json"
    key_path = tmp_path / "public.pem"
    bundle_path.write_text(json.dumps(bundle), encoding="utf-8")
    key_path.write_bytes(public)
    monkeypatch.setattr(verify_gates, "COMMAND_GATES", ())
    monkeypatch.setattr(verify_gates, "EVIDENCE_ROOT", tmp_path / "evidence")
    monkeypatch.setattr(verify_gates, "_release_material_digest", lambda: material_digest)

    report = verify_gates.run_all(
        approval_bundle=bundle_path, approver_public_key=key_path
    )

    assert report["automated_status"] == "PASS"
    assert report["human_status"] == "PASS"
    assert report["release_eligible"] is True


def test_release_gate_fails_when_postgres_suite_would_be_skipped(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.delenv("INVST_TEST_POSTGRES_DSN", raising=False)
    monkeypatch.setattr(
        verify_gates,
        "COMMAND_GATES",
        (
            verify_gates.CommandGate(
                "tests",
                ("not-invoked",),
                required_env=("INVST_TEST_POSTGRES_DSN",),
            ),
        ),
    )
    monkeypatch.setattr(verify_gates, "EVIDENCE_ROOT", tmp_path / "evidence")

    report = verify_gates.run_all()

    assert report["automated_status"] == "FAIL"
    assert report["automated_gates"] == [
        {
            "name": "tests",
            "status": "FAIL",
            "duration_ms": 0,
            "summary": (
                "required integration-test environment is missing: "
                "INVST_TEST_POSTGRES_DSN"
            ),
        }
    ]
