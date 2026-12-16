"""CLI entrypoint for ``python3 -B -m maps.builders.elevation`` (#199)."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from maps.builders.elevation.builder import (
    DEFAULT_BASE_URL,
    DEFAULT_CATALOG_REVISION,
    DEFAULT_EDITION,
    DEFAULT_PUBLISHED_AT,
    build_elevation,
)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m maps.builders.elevation",
        description="Build Provincetown elevation, topobathymetry, and harbor depth derivatives (#199).",
    )
    parser.add_argument(
        "--mode",
        choices=("offline", "live"),
        default="offline",
        help="Verification mode: 'offline' (local cleared/catalog grids + optional cached 3DEP) or 'live' (fetches USGS 3DEP 1m & NOAA NCEI QA).",
    )
    parser.add_argument(
        "--out-dir",
        type=Path,
        required=True,
        help="Output directory outside Git for built PMTiles, harbor_bathy.bin, QA reports, and manifest.",
    )
    parser.add_argument(
        "--source-dir",
        type=Path,
        default=None,
        help="Optional read-only path to cleared MacMillan derivative data directory.",
    )
    parser.add_argument(
        "--cache-dir",
        type=Path,
        default=None,
        help="Optional scratch cache directory outside Git for USGS 3DEP 10-ft GeoTIFF tiles.",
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
        "--catalog-revision",
        default=DEFAULT_CATALOG_REVISION,
        help=f"Catalog revision SHA recorded in manifest (default: {DEFAULT_CATALOG_REVISION}).",
    )
    parser.add_argument(
        "--base-url",
        default=DEFAULT_BASE_URL,
        help=f"Public delivery base URL (default: {DEFAULT_BASE_URL}).",
    )
    parser.add_argument(
        "--minzoom",
        type=int,
        default=10,
        help="Minimum Web Mercator zoom for raster PMTiles (default: 10).",
    )
    parser.add_argument(
        "--maxzoom",
        type=int,
        default=14,
        help="Maximum Web Mercator zoom for raster PMTiles (default: 14).",
    )
    parser.add_argument(
        "--sync-builder-dir",
        type=Path,
        default=None,
        help="Optional directory to receive manifest.json, qa_report.json, coverage.json, and relief_preview.png.",
    )
    args = parser.parse_args(argv)

    result = build_elevation(
        catalog_root=args.catalog_root,
        out_dir=args.out_dir,
        mode=args.mode,
        source_dir=args.source_dir,
        cache_dir=args.cache_dir,
        edition=args.edition,
        published_at=args.published_at,
        catalog_revision=args.catalog_revision,
        base_url=args.base_url,
        minzoom=args.minzoom,
        maxzoom=args.maxzoom,
        sync_builder_dir=args.sync_builder_dir,
    )
    print(json.dumps(result, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
