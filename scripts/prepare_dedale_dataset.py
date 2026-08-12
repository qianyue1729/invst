"""Prepare the pinned seven-file DEDALE pressure-test corpus."""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path

from invst.demo.dedale import (
    DEDALE_SCENARIO_ID,
    download_dedale_archives,
    partition_dedale_archives,
    verify_dedale_archives,
    write_dedale_provenance,
)


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--root",
        type=Path,
        default=Path(".demo") / "datasets" / DEDALE_SCENARIO_ID,
    )
    parser.add_argument(
        "--action",
        choices=("all", "download", "convert", "verify"),
        default="all",
    )
    parser.add_argument("--connections", type=int, default=8)
    parser.add_argument("--download-part-mib", type=int, default=32)
    parser.add_argument("--partition-part-mib", type=int, default=32)
    parser.add_argument(
        "--mirror-root",
        default=os.getenv("INVST_DEDALE_MIRROR_ROOT", ""),
        help="Optional HTTP(S) base URL containing byte-identical archive names.",
    )
    return parser


def main() -> None:
    args = _parser().parse_args()
    root = args.root.resolve()
    root.mkdir(parents=True, exist_ok=True)
    if args.action in {"all", "download"}:
        files = download_dedale_archives(
            root,
            connections=args.connections,
            part_size=args.download_part_mib * 1024 * 1024,
            mirror_root=args.mirror_root,
        )
        write_dedale_provenance(root, files)
    if args.action == "verify":
        verified = verify_dedale_archives(root)
        write_dedale_provenance(root, verified)
        print(f"Verified {len(verified)} pinned DEDALE archives", flush=True)
    if args.action in {"all", "convert"}:
        manifest = partition_dedale_archives(root, part_bytes=args.partition_part_mib * 1024 * 1024)
        print(
            json.dumps(
                {
                    "dataset_id": manifest["dataset_id"],
                    "rows": manifest["rows"],
                    "partition_count": manifest["partition_count"],
                    "partitioned_bytes": manifest["partitioned_bytes"],
                    "elapsed_seconds": manifest["elapsed_seconds"],
                },
                indent=2,
            ),
            flush=True,
        )


if __name__ == "__main__":
    main()
