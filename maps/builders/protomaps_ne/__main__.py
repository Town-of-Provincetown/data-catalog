"""CLI entrypoint for the New England Protomaps vector tile extractor (#194).

Usage::

    python -B -m maps.builders.protomaps_ne build --output /path/to/protomaps-new-england.pmtiles [--layers basemap|all]
    python -B -m maps.builders.protomaps_ne verify --archive /path/to/protomaps-new-england.pmtiles [--manifest manifest.json]
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Sequence

from maps.builders.global_basemap._tiles import verify_pmtiles
from maps.builders.protomaps_ne.build import (
    BASEMAP_LAYERS,
    DEFAULT_EDITION,
    DEFAULT_FETCH_WORKERS,
    DEFAULT_MAX_CHUNK_BYTES,
    DEFAULT_MAX_GAP_BYTES,
    DEFAULT_PUBLIC_BASE_URL,
    MANIFEST_PATH,
    NE_BOUNDS,
    NE_MAXZOOM,
    NE_MINZOOM,
    SOURCES_PATH,
    build_protomaps_ne,
)


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m maps.builders.protomaps_ne",
        description="Extract and verify the New England Protomaps PMTiles v3 basemap (#194).",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_build = sub.add_parser("build", help="Extract NE z0-z14 PMTiles from pinned Protomaps archive")
    p_build.add_argument("--output", required=True, type=Path, help="Output .pmtiles path (outside Git)")
    p_build.add_argument("--source-url", default=None, help="Override pinned Protomaps PMTiles URL")
    p_build.add_argument("--layers", choices=("basemap", "all"), default="basemap")
    p_build.add_argument("--edition", default=DEFAULT_EDITION)
    p_build.add_argument("--minzoom", type=int, default=NE_MINZOOM)
    p_build.add_argument("--maxzoom", type=int, default=NE_MAXZOOM)
    p_build.add_argument("--max-gap", type=int, default=DEFAULT_MAX_GAP_BYTES)
    p_build.add_argument("--max-chunk", type=int, default=DEFAULT_MAX_CHUNK_BYTES)
    p_build.add_argument("--fetch-workers", type=int, default=DEFAULT_FETCH_WORKERS)
    p_build.add_argument("--filter-workers", type=int, default=None)
    p_build.add_argument("--sources", type=Path, default=SOURCES_PATH)
    p_build.add_argument("--manifest-out", type=Path, default=None)
    p_build.add_argument("--public-base-url", default=DEFAULT_PUBLIC_BASE_URL)

    p_verify = sub.add_parser("verify", help="Verify a New England Protomaps PMTiles v3 archive")
    p_verify.add_argument("--archive", required=True, type=Path)
    p_verify.add_argument("--sha256", default=None)
    p_verify.add_argument("--manifest", type=Path, default=None)

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)

    if args.command == "build":
        res = build_protomaps_ne(
            args.output,
            source_url=args.source_url,
            min_zoom=args.minzoom,
            max_zoom=args.maxzoom,
            layers_mode=args.layers,
            edition=args.edition,
            max_gap=args.max_gap,
            max_chunk=args.max_chunk,
            fetch_workers=args.fetch_workers,
            filter_workers=args.filter_workers,
            sources_path=args.sources,
            manifest_out=args.manifest_out,
            public_base_url=args.public_base_url,
        )
        summary = {
            "ok": res["ok"],
            "size_bytes": res["size_bytes"],
            "sha256": res["sha256"],
            "layers_mode": res["layers_mode"],
            "retained_layers": res["retained_layers"],
            "addressed_tiles_resolved": res["addressed_tiles_resolved"],
            "tiles_written": res["tiles_written"],
            "unique_source_blobs": res["unique_source_blobs"],
            "dropped_empty_blobs": res["dropped_empty_blobs"],
            "leaf_dir_fetches": res["leaf_dir_fetches"],
            "coalesced_range_requests": res["coalesced_range_requests"],
            "wire_bytes_fetched": res["wire_bytes_fetched"],
            "overfetch_percent": res["overfetch_percent"],
            "duration_seconds": res["duration_seconds"],
            "vector_layers": res["verification"]["vector_layers"],
        }
        print(json.dumps(summary, indent=2))
        return 0

    if args.command == "verify":
        manifest_arg = args.manifest if args.manifest is not None else (MANIFEST_PATH if MANIFEST_PATH.is_file() else None)
        res = verify_pmtiles(
            args.archive,
            expected_sha256=args.sha256,
            manifest_path=manifest_arg,
            expected_minzoom=NE_MINZOOM,
            expected_maxzoom=NE_MAXZOOM,
            required_layers=BASEMAP_LAYERS,
            expected_bounds=NE_BOUNDS,
        )
        print(json.dumps(res, indent=2))
        return 0 if res.get("ok") else 1

    return 2


if __name__ == "__main__":
    raise SystemExit(main())
