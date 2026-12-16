"""CLI entrypoint for #198 roads, paths, pier geometry, and coastal structures builder."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from maps.builders.roads_pier.builder import (
    DEFAULT_BASE_URL,
    DEFAULT_CATALOG_REVISION,
    DEFAULT_EDITION,
    DEFAULT_PUBLISHED_AT,
    build_roads_pier,
)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Build Provincetown public roads, trails, MacMillan Pier geometry, and coastal structures (#198)."
    )
    parser.add_argument("--mode", choices=("offline", "live"), default="offline")
    parser.add_argument("--out-dir", type=Path, required=True, help="Output directory (outside Git for PMTiles binaries)")
    parser.add_argument("--cache-dir", type=Path, default=None, help="Optional scratch cache dir for live upstream JSONs")
    parser.add_argument("--catalog-root", type=Path, default=None, help="Catalog repository root")
    parser.add_argument("--edition", default=DEFAULT_EDITION)
    parser.add_argument("--published-at", default=DEFAULT_PUBLISHED_AT)
    parser.add_argument("--catalog-revision", default=DEFAULT_CATALOG_REVISION)
    parser.add_argument("--base-url", default=DEFAULT_BASE_URL)
    parser.add_argument(
        "--update-checked-in",
        action="store_true",
        help="Also write UTF-8 manifest/GeoJSON/summary/residual/label JSON artifacts into maps/builders/roads_pier/",
    )
    parser.add_argument(
        "--require-proj-grid",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="Require us_noaa_nehpgn.tif and control-point tolerances (default: true for --mode live or --update-checked-in).",
    )
    args = parser.parse_args(argv)

    res = build_roads_pier(
        mode=args.mode,
        out_dir=args.out_dir,
        catalog_root=args.catalog_root,
        cache_dir=args.cache_dir,
        edition=args.edition,
        published_at=args.published_at,
        catalog_revision=args.catalog_revision,
        base_url=args.base_url,
        update_checked_in=args.update_checked_in,
        require_proj_grid=args.require_proj_grid,
    )
    print(
        json.dumps(
            {
                "mode": res["mode"],
                "pmtiles_path": res["pmtiles_path"],
                "pmtiles_sha256": res["pmtiles_sha256"],
                "pmtiles_size_bytes": res["pmtiles_size_bytes"],
                "road_segments_total": res["road_segments_total"],
                "pier_features_total": res["pier_features_total"],
                "pier_bents": res["pier_bents"],
                "coastal_structures": res["coastal_structures"],
                "count_parity_exact": res["summary"]["count_parity_exact"],
                "proj_grid": res["residuals"]["proj_grid"],
                "proj_grid_active": res["residuals"]["proj_grid_active"],
                "crs_within_tolerance": res["residuals"]["crs_round_trip"]["within_tolerance"],
                "bce_within_tolerance": res["residuals"]["bce_pier_control_network"]["within_tolerance"],
                "pier_origin_vertex_ft": res["residuals"]["pier_alignment"]["macmillan_pier_origin"]["nearest_vertex_ft"],
                "pier_thead_vertex_ft": res["residuals"]["pier_alignment"]["macmillan_pier_t_head"]["nearest_vertex_ft"],
            },
            indent=2,
        )
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
