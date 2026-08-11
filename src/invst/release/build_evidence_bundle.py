"""Build a deterministic, secret-free release evidence bundle."""

import json
import tomllib
from pathlib import Path
from typing import Any, Final

from invst.application.ids import canonical_digest
from invst.contracts.export import SNAPSHOT_DIRECTORY
from invst.prompts.bundle import PromptBundle
from invst.release.verify_gates import EVIDENCE_ROOT, HUMAN_GATES, run_all

ROOT: Final = Path(__file__).resolve().parents[3]


def _file_digests(paths: list[Path]) -> list[dict[str, str]]:
    return [
        {
            "path": path.relative_to(ROOT).as_posix(),
            "sha256": canonical_digest(path.read_text(encoding="utf-8")),
        }
        for path in sorted(paths)
    ]


def _sbom() -> dict[str, Any]:
    lock = tomllib.loads((ROOT / "uv.lock").read_text(encoding="utf-8"))
    packages = [
        {"name": package["name"], "version": package.get("version", "workspace")}
        for package in lock["package"]
    ]
    return {
        "bomFormat": "CycloneDX-compatible-summary",
        "specVersion": "1.6",
        "components": sorted(packages, key=lambda item: item["name"]),
    }


def build() -> Path:
    bundle = PromptBundle.load()
    report = run_all()
    payloads: dict[str, Any] = {
        "sbom.json": _sbom(),
        "schema-digests.json": _file_digests(list(SNAPSHOT_DIRECTORY.glob("*.json"))),
        "migration-digests.json": _file_digests(list((ROOT / "migrations").glob("*.sql"))),
        "prompt-bundle.json": {
            "bundle_digest": canonical_digest(
                {
                    "core": bundle.core_policy,
                    "sop": bundle.sop,
                    "phases": {
                        phase.value: value
                        for phase, value in bundle.phase_contracts.items()
                    },
                }
            ),
            "phase_names": sorted(phase.value for phase in bundle.phase_contracts),
        },
        "human-gates.json": [{"name": name, "status": "PENDING"} for name in HUMAN_GATES],
        "gate-report-copy.json": report,
    }
    manifest_entries: list[dict[str, str]] = []
    EVIDENCE_ROOT.mkdir(parents=True, exist_ok=True)
    for filename, payload in payloads.items():
        text = json.dumps(payload, indent=2, sort_keys=True) + "\n"
        (EVIDENCE_ROOT / filename).write_text(text, encoding="utf-8")
        manifest_entries.append({"file": filename, "sha256": canonical_digest(text)})
    manifest = {
        "contract_version": "release-evidence-manifest.v1",
        "release_eligible": False,
        "files": sorted(manifest_entries, key=lambda item: item["file"]),
    }
    manifest["manifest_digest"] = canonical_digest(manifest)
    (EVIDENCE_ROOT / "manifest.json").write_text(
        json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    return EVIDENCE_ROOT


def main() -> int:
    print(build())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
