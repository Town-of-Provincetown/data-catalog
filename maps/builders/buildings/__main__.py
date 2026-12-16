"""CLI entrypoint for ``python3 -B -m maps.builders.buildings`` (#197)."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from maps.builders.buildings.builder import (
    DEFAULT_BASE_URL,
    DEFAULT_CATALOG_REVISION,
    DEFAULT_EDITION,
    DEFAULT_PUBLISHED_AT,
    build_buildings,
)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m maps.builders.buildings",
        description="Build Provincetown public building tiles, address lookup index, and v1 manifest (#197).",
    )
    parser.add_argument(
        "--mode",
        choices=("offline", "live"),
        default="offline",
        help="Data acquisition mode: 'offline' (V1 catalog samples) or 'live' (MassGIS REST API).",
    )
    parser.add_argument(
        "--out-dir",
        type=Path,
        required=True,
        help="Output directory outside Git for built PMTiles, GeoJSON, lookup index, and manifest.",
    )
    parser.add_argument(
        "--catalog-root",
        type=Path,
        default=Path(__file__).resolve().parents[3],
        help="Path to Town-of-Provincetown/data-catalog root.",
    )
    parser.add_argument(
        "--edition",
        default=DEFAULT_EDITION,
        help=f"Target edition string YYYY-MM-DD.N (default: {DEFAULT_EDITION}).",
    )
    parser.add_argument(
        "--published-at",
        default=DEFAULT_PUBLISHED_AT,
        help=f"UTC RFC 3339 timestamp ending in Z (default: {DEFAULT_PUBLISHED_AT}).",
    )
    parser.add_argument(
        "--base-url",
        default=DEFAULT_BASE_URL,
        help=f"Public delivery base URL (default: {DEFAULT_BASE_URL}).",
    )
    parser.add_argument(
        "--catalog-revision",
        default=DEFAULT_CATALOG_REVISION,
        help=f"Catalog revision SHA recorded in manifest (default: {DEFAULT_CATALOG_REVISION}).",
    )
    parser.add_argument(
        "--cache-dir",
        type=Path,
        default=None,
        help="Optional scratch cache directory outside Git for live MassGIS responses.",
    )
    parser.add_argument(
        "--sync-builder-dir",
        type=Path,
        default=None,
        help="Optional directory to receive small UTF-8 JSON/GeoJSON artifacts (never .pmtiles).",
    )
    args = parser.parse_args(argv)

    result = build_buildings(
        catalog_root=args.catalog_root,
        out_dir=args.out_dir,
        mode=args.mode,
        edition=args.edition,
        published_at=args.published_at,
        base_url=args.base_url,
        catalog_revision=args.catalog_revision,
        cache_dir=args.cache_dir,
        sync_builder_dir=args.sync_builder_dir,
    )
    print(json.dumps(result, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
