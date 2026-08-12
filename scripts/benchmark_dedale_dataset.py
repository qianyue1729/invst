"""Run the DEDALE read-only Provider without model or PostgreSQL overhead."""

from __future__ import annotations

import argparse
import json
import os
from datetime import UTC, datetime
from pathlib import Path
from time import perf_counter

from invst.demo.dataset import load_public_dataset
from invst.demo.dedale import DEDALE_SCENARIO_ID
from invst.demo.multiround import PublicDatasetReadonlyProvider


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--root",
        type=Path,
        default=Path(".demo") / "datasets" / DEDALE_SCENARIO_ID,
    )
    parser.add_argument("--scan-bytes", type=int, default=268_435_456)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    os.environ["INVST_DEMO_SCENARIO"] = DEDALE_SCENARIO_ID
    os.environ["INVST_DEDALE_SCAN_BYTES"] = str(args.scan_bytes)
    dataset = load_public_dataset(args.root.resolve())
    provider = PublicDatasetReadonlyProvider(dataset)
    results = []
    started = perf_counter()
    for frontier in dataset.evidence_rounds:
        result = provider.execute(
            {
                "read_only_proof": {"verdict": "VERIFIED"},
                "arguments": {"dataset_round": frontier["round_no"]},
            }
        )
        metrics = result.records[0]["details"]["pressure_scan"]
        results.append(
            {
                "round_no": frontier["round_no"],
                "title": frontier["title"],
                **metrics,
                "receipt_records": len(result.records),
                "cost_units": result.actual_cost_units,
            }
        )
    payload = {
        "contract_version": "dedale-provider-benchmark.v1",
        "created_at": datetime.now(UTC).isoformat(),
        "dataset": dataset.provenance,
        "scan_limit_bytes": args.scan_bytes,
        "total_elapsed_seconds": round(perf_counter() - started, 3),
        "frontiers": results,
        "all_sources_scanned": sorted(
            {source for item in results for source in item["sources_scanned"]}
        ),
    }
    rendered = json.dumps(payload, ensure_ascii=False, indent=2)
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(rendered, encoding="utf-8")
    print(rendered)


if __name__ == "__main__":
    main()
