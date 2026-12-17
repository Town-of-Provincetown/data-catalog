"""CLI for Town of Provincetown V5.4 connected-water flood grid builder (#210)."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from maps.builders.flood.builder import build_flood_grids


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="Build and verify V5.4 connected-water grids (#210)")
    p.add_argument("--edition", default="2026-12-16.8")
    p.add_argument("--out-dir", type=Path, default=None)
    args = p.parse_args(argv)
    res = build_flood_grids(edition=args.edition, bin_out_dir=args.out_dir, write_repo_metadata=True)
    print(json.dumps(res["parity_report"], indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
