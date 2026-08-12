"""Detached Ed25519 approvals for the human release gates."""

import argparse
import base64
import json
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import (
    Ed25519PrivateKey,
    Ed25519PublicKey,
)


def _signed_payload(bundle: Mapping[str, Any]) -> bytes:
    payload = {
        "contract_version": bundle["contract_version"],
        "subject_digest": bundle["subject_digest"],
        "approved_gates": list(bundle["approved_gates"]),
        "signer_id": bundle["signer_id"],
        "issued_at": bundle["issued_at"],
    }
    return json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()


def sign_approval(
    *,
    subject_digest: str,
    approved_gates: Sequence[str],
    signer_id: str,
    private_key_pem: bytes,
    issued_at: datetime | None = None,
) -> dict[str, Any]:
    key = serialization.load_pem_private_key(private_key_pem, password=None)
    if not isinstance(key, Ed25519PrivateKey):
        raise TypeError("release approval key must be Ed25519")
    bundle: dict[str, Any] = {
        "contract_version": "release-human-approval.v1",
        "subject_digest": subject_digest,
        "approved_gates": sorted(approved_gates),
        "signer_id": signer_id,
        "issued_at": (issued_at or datetime.now(UTC)).isoformat(),
    }
    bundle["signature_base64"] = base64.b64encode(key.sign(_signed_payload(bundle))).decode("ascii")
    return bundle


def verify_approval(
    *,
    bundle: Mapping[str, Any],
    public_key_pem: bytes,
    expected_subject_digest: str,
    expected_gates: Sequence[str],
) -> tuple[bool, str]:
    try:
        if bundle.get("contract_version") != "release-human-approval.v1":
            return False, "unsupported approval contract"
        if bundle.get("subject_digest") != expected_subject_digest:
            return False, "approval subject digest does not match release material"
        if sorted(bundle.get("approved_gates", [])) != sorted(expected_gates):
            return False, "approval does not cover every human gate"
        signer_id = str(bundle.get("signer_id", "")).strip()
        if not signer_id:
            return False, "approval signer_id is empty"
        datetime.fromisoformat(str(bundle["issued_at"])).astimezone(UTC)
        key = serialization.load_pem_public_key(public_key_pem)
        if not isinstance(key, Ed25519PublicKey):
            return False, "release approver key must be Ed25519"
        key.verify(
            base64.b64decode(str(bundle["signature_base64"]), validate=True),
            _signed_payload(bundle),
        )
    except Exception as error:
        return False, f"approval verification failed: {type(error).__name__}"
    return True, f"verified signer {signer_id}"


def sign_gate_report(
    *, report_path: Path, private_key_path: Path, output_path: Path, signer_id: str
) -> Path:
    report = json.loads(report_path.read_text(encoding="utf-8"))
    gates = [item["name"] for item in report["human_gates"]]
    bundle = sign_approval(
        subject_digest=report["approval_subject_digest"],
        approved_gates=gates,
        signer_id=signer_id,
        private_key_pem=private_key_path.read_bytes(),
    )
    output_path.write_text(json.dumps(bundle, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return output_path


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--gate-report", type=Path, required=True)
    parser.add_argument("--private-key", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--signer-id", required=True)
    args = parser.parse_args()
    sign_gate_report(
        report_path=args.gate_report,
        private_key_path=args.private_key,
        output_path=args.output,
        signer_id=args.signer_id,
    )
    print(args.output)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
