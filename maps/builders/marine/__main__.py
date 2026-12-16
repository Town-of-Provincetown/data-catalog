"""CLI entrypoint for #201 navigation aids, MassDEP eelgrass, and historical shorelines builder."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from maps.builders.marine.builder import (
    DEFAULT_BASE_URL,
    DEFAULT_CATALOG_REVISION,
    DEFAULT_EDITION,
    DEFAULT_PUBLISHED_AT,
    build_marine,
)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Build Provincetown public USCG nav aids, MassDEP eelgrass, and historical shorelines (#201)."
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
        help="Also write UTF-8 manifest/GeoJSON/QA JSON artifacts into maps/builders/marine/",
    )
    args = parser.parse_args(argv)

    res = build_marine(
        mode=args.mode,
        out_dir=args.out_dir,
        catalog_root=args.catalog_root,
        cache_dir=args.cache_dir,
        edition=args.edition,
        published_at=args.published_at,
        catalog_revision=args.catalog_revision,
        base_url=args.base_url,
        update_checked_in=args.update_checked_in,
    )
    print(
        json.dumps(
            {
                "mode": res["mode"],
                "pmtiles_path": res["pmtiles_path"],
                "pmtiles_sha256": res["pmtiles_sha256"],
                "pmtiles_size_bytes": res["pmtiles_size_bytes"],
                "nav_aid_count": res["nav_aid_count"],
                "eelgrass_count": res["eelgrass_count"],
                "eelgrass_total_acres": res["eelgrass_total_acres"],
                "shoreline_segment_count": res["shoreline_segment_count"],
                "shoreline_epochs": res["shoreline_epochs"],
            },
            indent=2,
        )
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
