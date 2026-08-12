"""Run reproducible automated release gates and enumerate human sign-offs."""

import argparse
import json
import os
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Final

from invst.application.ids import canonical_digest
from invst.release.approvals import verify_approval

ROOT: Final = Path(__file__).resolve().parents[3]
EVIDENCE_ROOT: Final = ROOT / "artifacts" / "release-evidence" / "latest"

HUMAN_GATES: Final = (
    "provider-backed model quality thresholds",
    "production case/query/token/cost budgets",
    "real read-only data-source connection and rate mapping",
    "production KMS, object-store IAM, and retention policy",
    "candidate asset version and reviewer/raw-reader role assignments",
    "AUTO_ESCALATION_ENABLED plus the exact approved asset allowlist",
)


@dataclass(frozen=True, slots=True)
class CommandGate:
    name: str
    command: tuple[str, ...]
    required_env: tuple[str, ...] = ()


COMMAND_GATES: Final = (
    CommandGate(
        "tests",
        (sys.executable, "-m", "pytest", "tests", "-q"),
        required_env=("INVST_TEST_POSTGRES_DSN",),
    ),
    CommandGate("ruff", (sys.executable, "-m", "ruff", "check", "src", "tests")),
    CommandGate("types", (sys.executable, "-m", "basedpyright")),
    CommandGate("schemas", (sys.executable, "-m", "invst.contracts.export", "--check")),
    CommandGate(
        "no-close-capability",
        (sys.executable, "-m", "invst.tools.assert_no_close_capability"),
    ),
)


def _summary(output: str) -> str:
    lines = [line.strip() for line in output.splitlines() if line.strip()]
    return lines[-1][:500] if lines else "no output"


def _release_material_digest() -> str:
    roots = (ROOT / "src", ROOT / "migrations", ROOT / "specs")
    files = [
        path
        for root in roots
        for path in root.rglob("*")
        if path.is_file() and "__pycache__" not in path.parts
    ]
    files.extend([ROOT / "pyproject.toml", ROOT / "uv.lock"])
    return canonical_digest(
        [
            {
                "path": path.relative_to(ROOT).as_posix(),
                "digest": canonical_digest(path.read_bytes().hex()),
            }
            for path in sorted(files)
        ]
    )


def _human_gate_result(
    *,
    subject_digest: str,
    approval_bundle: Path | None,
    approver_public_key: Path | None,
) -> tuple[str, str]:
    if approval_bundle is None and approver_public_key is None:
        return "PENDING", "no signed approval bundle configured"
    if approval_bundle is None or approver_public_key is None:
        return "FAIL", "approval bundle and public key must be configured together"
    try:
        bundle = json.loads(approval_bundle.read_text(encoding="utf-8"))
        public_key = approver_public_key.read_bytes()
    except Exception as error:
        return "FAIL", f"approval material could not be read: {type(error).__name__}"
    valid, detail = verify_approval(
        bundle=bundle,
        public_key_pem=public_key,
        expected_subject_digest=subject_digest,
        expected_gates=HUMAN_GATES,
    )
    return ("PASS" if valid else "FAIL"), detail


def run_all(
    *,
    approval_bundle: Path | None = None,
    approver_public_key: Path | None = None,
) -> dict[str, object]:
    results: list[dict[str, object]] = []
    for gate in COMMAND_GATES:
        started = time.perf_counter()
        missing_env = [name for name in gate.required_env if not os.getenv(name)]
        if missing_env:
            results.append(
                {
                    "name": gate.name,
                    "status": "FAIL",
                    "duration_ms": 0,
                    "summary": (
                        "required integration-test environment is missing: "
                        + ", ".join(missing_env)
                    ),
                }
            )
            continue
        command_env = os.environ.copy()
        if gate.name == "tests":
            command_env["INVST_REQUIRE_POSTGRES_TESTS"] = "true"
        completed = subprocess.run(
            gate.command,
            cwd=ROOT,
            env=command_env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
        )
        results.append(
            {
                "name": gate.name,
                "status": "PASS" if completed.returncode == 0 else "FAIL",
                "duration_ms": round((time.perf_counter() - started) * 1000),
                "summary": _summary(completed.stdout + "\n" + completed.stderr),
            }
        )
    automated_pass = all(item["status"] == "PASS" for item in results)
    approval_subject_digest = canonical_digest(
        {
            "contract_version": "release-approval-subject.v1",
            "release_material_digest": _release_material_digest(),
            "automated_gates": [
                {"name": item["name"], "status": item["status"]} for item in results
            ],
            "human_gates": list(HUMAN_GATES),
        }
    )
    approval_bundle = approval_bundle or (
        Path(value) if (value := os.getenv("INVST_RELEASE_APPROVAL_BUNDLE")) else None
    )
    approver_public_key = approver_public_key or (
        Path(value) if (value := os.getenv("INVST_RELEASE_APPROVER_PUBLIC_KEY")) else None
    )
    human_status, approval_detail = _human_gate_result(
        subject_digest=approval_subject_digest,
        approval_bundle=approval_bundle,
        approver_public_key=approver_public_key,
    )
    report: dict[str, object] = {
        "contract_version": "release-gate-report.v1",
        "automated_status": "PASS" if automated_pass else "FAIL",
        "release_eligible": automated_pass and human_status == "PASS",
        "human_status": human_status,
        "approval_subject_digest": approval_subject_digest,
        "approval_detail": approval_detail,
        "automated_gates": results,
        "human_gates": [{"name": name, "status": human_status} for name in HUMAN_GATES],
    }
    report["report_digest"] = canonical_digest(report)
    EVIDENCE_ROOT.mkdir(parents=True, exist_ok=True)
    (EVIDENCE_ROOT / "gate-report.json").write_text(
        json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    return report


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--all", action="store_true", required=True)
    parser.add_argument("--require-human-approvals", action="store_true")
    parser.add_argument("--approval-bundle", type=Path)
    parser.add_argument("--approver-public-key", type=Path)
    arguments = parser.parse_args()
    report = run_all(
        approval_bundle=arguments.approval_bundle,
        approver_public_key=arguments.approver_public_key,
    )
    print(json.dumps(report, indent=2, sort_keys=True))
    if report["automated_status"] != "PASS":
        return 1
    if arguments.require_human_approvals and report["human_status"] != "PASS":
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
