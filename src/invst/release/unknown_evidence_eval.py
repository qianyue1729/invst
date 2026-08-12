"""Run the provider-backed hidden-truth evaluation over the public demo scenario."""

import argparse
import json
import os
import re
from pathlib import Path
from uuid import uuid4

from dotenv import load_dotenv

from invst.demo.graph import OfflineDemoChatModel, _load_model
from invst.demo.multiround import PublicDatasetDemoRuntime

PROJECT_ROOT = Path(__file__).resolve().parents[3]
DEFAULT_OUTPUT = PROJECT_ROOT / "artifacts" / "model-eval" / "unknown-evidence-latest.json"


def run_evaluation(*, dsn: str, output: Path) -> dict[str, object]:
    load_dotenv(PROJECT_ROOT / ".env", override=False)
    model, provider_key = _load_model()
    if isinstance(model, OfflineDemoChatModel):
        raise RuntimeError(
            "unknown-evidence release evaluation requires a provider-backed model; "
            "INVST_DEMO_MODE resolved to offline"
        )
    payload: dict[str, object] = {
        "contract_version": "provider-unknown-evidence-eval.v1",
        "provider_profile": provider_key,
        "model_class": type(model).__name__,
    }
    try:
        runtime = PublicDatasetDemoRuntime(
            dsn=dsn,
            model=model,
            provider_key=provider_key,
            project_root=PROJECT_ROOT,
        )
        payload["dataset_id"] = runtime.dataset.provenance["id"]
        result = runtime.investigate(
            thread_id=f"unknown-evidence-eval-{uuid4()}",
            user_question=(
                "Independently investigate the current multi-host alert. Choose evidence queries, "
                "normalize Receipt-bound observations, and conclude only from the canonical graph."
            ),
        )
    except Exception as error:
        message = re.sub(
            r"(?i)(api[_ -]?key|authorization)(['\"=: ]+)[^\s,'\"}]+",
            r"\1\2<redacted>",
            str(error),
        )
        payload["evaluation"] = {
            "contract_version": "unknown-evidence-model-evaluation.v1",
            "status": "ERROR",
            "hidden_truth_exposed_to_model": False,
            "error_type": type(error).__name__,
            "error_message": message[:1000],
        }
    else:
        payload.update(
            {
                "case_id": str(result.case_id),
                "task_id": str(result.task_id),
                "investigation_result": result.report.result.value,
                "activation_count": result.activation_count,
                "committed_rounds": result.committed_rounds,
                "receipt_count": len(result.receipts),
                "model_invocations": result.model_invocations,
                "evaluation": result.model_evaluation,
            }
        )
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    return payload


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--dsn",
        default=os.getenv(
            "INVST_TEST_POSTGRES_DSN",
            "postgresql://invst:invst-dev-only@127.0.0.1:5432/invst",
        ),
    )
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    arguments = parser.parse_args()
    result = run_evaluation(dsn=arguments.dsn, output=arguments.output)
    print(json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True))
    evaluation = result["evaluation"]
    if not isinstance(evaluation, dict) or evaluation.get("status") != "PASS":
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
