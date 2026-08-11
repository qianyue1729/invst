"""Run reproducible automated release gates and enumerate human sign-offs."""

import argparse
import json
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Final

from invst.application.ids import canonical_digest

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


COMMAND_GATES: Final = (
    CommandGate("tests", (sys.executable, "-m", "pytest", "tests", "-q")),
    CommandGate("ruff", (sys.executable, "-m", "ruff", "check", "src", "tests")),
    CommandGate("types", (sys.executable, "-m", "basedpyright")),
    CommandGate(
        "schemas", (sys.executable, "-m", "invst.contracts.export", "--check")
    ),
    CommandGate(
        "no-close-capability",
        (sys.executable, "-m", "invst.tools.assert_no_close_capability"),
    ),
)


def _summary(output: str) -> str:
    lines = [line.strip() for line in output.splitlines() if line.strip()]
    return lines[-1][:500] if lines else "no output"


def run_all() -> dict[str, object]:
    results: list[dict[str, object]] = []
    for gate in COMMAND_GATES:
        started = time.perf_counter()
        completed = subprocess.run(
            gate.command,
            cwd=ROOT,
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
    report: dict[str, object] = {
        "contract_version": "release-gate-report.v1",
        "automated_status": "PASS" if automated_pass else "FAIL",
        "release_eligible": False,
        "human_status": "PENDING",
        "automated_gates": results,
        "human_gates": [{"name": name, "status": "PENDING"} for name in HUMAN_GATES],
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
    arguments = parser.parse_args()
    report = run_all()
    print(json.dumps(report, indent=2, sort_keys=True))
    if report["automated_status"] != "PASS":
        return 1
    if arguments.require_human_approvals and report["human_status"] != "PASS":
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
