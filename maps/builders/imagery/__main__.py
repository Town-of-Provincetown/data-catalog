"""CLI entrypoint for #200 direct-access satellite and MassGIS aerial imagery integration."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from maps.builders.imagery.builder import (
    DEFAULT_CATALOG_REVISION,
    DEFAULT_EDITION,
    DEFAULT_PUBLISHED_AT,
    build_imagery,
)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Build and validate Provincetown direct-access satellite and MassGIS aerial imagery manifest (#200)."
    )
    parser.add_argument("--mode", choices=("offline", "live"), default="offline")
    parser.add_argument("--out-dir", type=Path, required=True, help="Output directory for manifest and policy JSON")
    parser.add_argument("--catalog-root", type=Path, default=None, help="Catalog repository root")
    parser.add_argument("--edition", default=DEFAULT_EDITION)
    parser.add_argument("--published-at", default=DEFAULT_PUBLISHED_AT)
    parser.add_argument("--catalog-revision", default=DEFAULT_CATALOG_REVISION)
    parser.add_argument(
        "--update-checked-in",
        action="store_true",
        help="Also write manifest.json and imagery_policy.json into maps/builders/imagery/",
    )
    args = parser.parse_args(argv)

    res = build_imagery(
        mode=args.mode,
        out_dir=args.out_dir,
        catalog_root=args.catalog_root,
        edition=args.edition,
        published_at=args.published_at,
        catalog_revision=args.catalog_revision,
        update_checked_in=args.update_checked_in,
    )
    print(
        json.dumps(
            {
                "mode": res["mode"],
                "asset_count": res["asset_count"],
                "all_direct": res["all_direct"],
                "all_prohibited_redistribution": res["all_prohibited_redistribution"],
                "landmarks_verified": res["landmarks_verified"],
                "satellite_encloses_massgis": res["satellite_encloses_massgis"],
                "live_probe_status": res["live_probe_status"],
            },
            indent=2,
        )
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
