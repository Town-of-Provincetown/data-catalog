"""CLI entrypoint for the lightweight global vector basemap builder (#193).

Usage::

    python -B -m maps.builders.global_basemap build --output /path/to/global-basemap.pmtiles --cache-dir <cache-dir>
    python -B -m maps.builders.global_basemap verify --archive /path/to/global-basemap.pmtiles [--manifest manifest.json]
    python -B -m maps.builders.global_basemap telemetry --archive /path/to/global-basemap.pmtiles [--output telemetry.json]
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Sequence

from maps.builders.global_basemap._tiles import measure_range_pan_telemetry, verify_pmtiles
from maps.builders.global_basemap.build import (
    ASSET_ID,
    DEFAULT_EDITION,
    DEFAULT_FILENAME,
    DEFAULT_PUBLIC_BASE_URL,
    GLOBAL_BOUNDS,
    GLOBAL_MAXZOOM,
    GLOBAL_MINZOOM,
    MANIFEST_PATH,
    NORTH_ATLANTIC_PAN_VIEWPOINTS,
    REQUIRED_LAYERS,
    SOURCES_PATH,
    TELEMETRY_PATH,
    build_global_basemap,
)


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m maps.builders.global_basemap",
        description="Build, verify, and measure partial-read telemetry for the global vector basemap (#193).",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_build = sub.add_parser("build", help="Download Natural Earth v5.1.2 and compile global PMTiles v3")
    p_build.add_argument("--output", required=True, type=Path, help="Output .pmtiles path (outside Git)")
    p_build.add_argument("--cache-dir", required=True, type=Path, help="Cache directory for Natural Earth GeoJSONs")
    p_build.add_argument("--edition", default=DEFAULT_EDITION, help="Manifest/asset edition")
    p_build.add_argument("--minzoom", type=int, default=GLOBAL_MINZOOM)
    p_build.add_argument("--maxzoom", type=int, default=GLOBAL_MAXZOOM)
    p_build.add_argument("--sources", type=Path, default=SOURCES_PATH)
    p_build.add_argument("--update-sources-pins", action="store_true")
    p_build.add_argument("--manifest-out", type=Path, default=None)
    p_build.add_argument("--telemetry-out", type=Path, default=None)
    p_build.add_argument("--published-root", type=Path, default=None)
    p_build.add_argument("--public-base-url", default=DEFAULT_PUBLIC_BASE_URL)

    p_verify = sub.add_parser("verify", help="Verify a global basemap PMTiles v3 archive")
    p_verify.add_argument("--archive", required=True, type=Path)
    p_verify.add_argument("--sha256", default=None)
    p_verify.add_argument("--manifest", type=Path, default=None)

    p_tel = sub.add_parser("telemetry", help="Measure real HTTP 206 partial-read regional-pan telemetry")
    p_tel.add_argument("--archive", required=True, type=Path)
    p_tel.add_argument("--edition", default=DEFAULT_EDITION)
    p_tel.add_argument("--published-root", type=Path, default=None)
    p_tel.add_argument("--output", type=Path, default=None)

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)

    if args.command == "build":
        res = build_global_basemap(
            args.output,
            cache_dir=args.cache_dir,
            edition=args.edition,
            min_zoom=args.minzoom,
            max_zoom=args.maxzoom,
            sources_path=args.sources,
            update_sources_pins=args.update_sources_pins,
            manifest_out=args.manifest_out,
            telemetry_out=args.telemetry_out,
            published_root=args.published_root,
            public_base_url=args.public_base_url,
        )
        summary = {
            "ok": res["ok"],
            "size_bytes": res["size_bytes"],
            "sha256": res["sha256"],
            "tiles_written": res["tiles_written"],
            "vector_layers": res["verification"]["vector_layers"],
            "pan_http_requests": res["telemetry"]["http_requests"],
            "pan_wire_bytes": res["telemetry"]["wire_bytes_transferred"],
            "pan_savings_percent": res["telemetry"]["savings_percent"],
        }
        print(json.dumps(summary, indent=2))
        return 0

    if args.command == "verify":
        manifest_arg = args.manifest if args.manifest is not None else (MANIFEST_PATH if MANIFEST_PATH.is_file() else None)
        res = verify_pmtiles(
            args.archive,
            expected_sha256=args.sha256,
            manifest_path=manifest_arg,
            expected_minzoom=GLOBAL_MINZOOM,
            expected_maxzoom=GLOBAL_MAXZOOM,
            required_layers=REQUIRED_LAYERS,
            expected_bounds=GLOBAL_BOUNDS,
        )
        print(json.dumps(res, indent=2))
        return 0 if res.get("ok") else 1

    if args.command == "telemetry":
        tel = measure_range_pan_telemetry(
            args.archive,
            asset_id=ASSET_ID,
            edition=args.edition,
            filename=args.archive.name or DEFAULT_FILENAME,
            viewpoints=NORTH_ATLANTIC_PAN_VIEWPOINTS,
            published_root=args.published_root,
        )
        if args.output is not None:
            args.output.write_text(json.dumps(tel, indent=2) + "\n", encoding="utf-8")
        print(json.dumps(tel, indent=2))
        return 0 if tel.get("all_206") and tel.get("all_tiles_found") else 1

    return 2


if __name__ == "__main__":
    raise SystemExit(main())
