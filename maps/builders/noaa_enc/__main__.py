"""CLI entrypoint for NOAA S-57 ENC shoals & detailed nautical layers builder (#195).

Usage::

    python -B -m maps.builders.noaa_enc build \\
        --shoals-output /path/to/shoals-new-england.pmtiles \\
        --detail-output /path/to/noaa-enc-new-england.pmtiles \\
        --cache-dir <scratch>/enc_cache
    python -B -m maps.builders.noaa_enc verify \\
        --shoals-archive /path/to/shoals-new-england.pmtiles \\
        --detail-archive /path/to/noaa-enc-new-england.pmtiles
    python -B -m maps.builders.noaa_enc qa [--qa-report maps/builders/noaa_enc/qa_report.json]
    python -B -m maps.builders.noaa_enc manifest [--manifest maps/builders/noaa_enc/manifest.json]
"""

from __future__ import annotations

import argparse
import json
from collections.abc import Sequence
from pathlib import Path

from maps.builders.global_basemap._tiles import lonlat_to_zxy, verify_pmtiles
from maps.builders.noaa_enc.build import (
    DEFAULT_EDITION,
    DEFAULT_PUBLIC_BASE_URL,
    DETAIL_LAYERS,
    DETAIL_MAXZOOM,
    DETAIL_MINZOOM,
    MANIFEST_PATH,
    NE_BOUNDS,
    PROVINCETOWN_LAT,
    PROVINCETOWN_LON,
    QA_REPORT_PATH,
    SHOALS_LAYERS,
    SHOALS_MAXZOOM,
    SHOALS_MINZOOM,
    SOURCES_PATH,
    build_noaa_enc,
)


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m maps.builders.noaa_enc",
        description="Compile and verify NOAA S-57 ENC shoals (z0-9) and detailed (z10-14) PMTiles (#195).",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_build = sub.add_parser("build", help="Compile live 5-state NOAA S-57 ENCs into 2 PMTiles v3 archives")
    p_build.add_argument("--shoals-output", required=True, type=Path)
    p_build.add_argument("--detail-output", required=True, type=Path)
    p_build.add_argument("--cache-dir", required=True, type=Path)
    p_build.add_argument("--edition", default=DEFAULT_EDITION)
    p_build.add_argument("--sources", type=Path, default=SOURCES_PATH)
    p_build.add_argument("--update-sources-pins", action="store_true")
    p_build.add_argument("--manifest-out", type=Path, default=None)
    p_build.add_argument("--qa-out", type=Path, default=None)
    p_build.add_argument("--public-base-url", default=DEFAULT_PUBLIC_BASE_URL)
    p_build.add_argument("--workers", type=int, default=2)
    p_build.add_argument("--force-download", action="store_true")

    p_verify = sub.add_parser("verify", help="Verify built shoals and/or detailed ENC PMTiles archives")
    p_verify.add_argument("--shoals-archive", type=Path, default=None)
    p_verify.add_argument("--detail-archive", type=Path, default=None)
    p_verify.add_argument("--manifest", type=Path, default=None)

    p_qa = sub.add_parser("qa", help="Inspect and summarize the compiled NOAA ENC QA report")
    p_qa.add_argument("--qa-report", type=Path, default=QA_REPORT_PATH)

    p_mf = sub.add_parser("manifest", help="Inspect the NOAA ENC manifest summary")
    p_mf.add_argument("--manifest", type=Path, default=MANIFEST_PATH)

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)

    if args.command == "build":
        res = build_noaa_enc(
            args.shoals_output,
            args.detail_output,
            cache_dir=args.cache_dir,
            edition=args.edition,
            sources_path=args.sources,
            update_sources_pins=args.update_sources_pins,
            manifest_out=args.manifest_out,
            qa_out=args.qa_out,
            public_base_url=args.public_base_url,
            workers=args.workers,
            reuse_existing=not args.force_download,
        )
        qa = res["qa_report"]
        summary = {
            "ok": res["ok"],
            "duration_seconds": res["duration_seconds"],
            "shoals": {
                "size_bytes": res["shoals"]["size_bytes"],
                "sha256": res["shoals"]["sha256"],
                "zooms": [res["shoals"]["min_zoom"], res["shoals"]["max_zoom"]],
                "vector_layers": res["shoals"]["vector_layers"],
                "addressed_tiles": res["shoals"]["addressed_tiles_count"],
                "unique_blobs": res["shoals"]["tile_contents_count"],
            },
            "detail": {
                "size_bytes": res["detail"]["size_bytes"],
                "sha256": res["detail"]["sha256"],
                "zooms": [res["detail"]["min_zoom"], res["detail"]["max_zoom"]],
                "vector_layers": res["detail"]["vector_layers"],
                "addressed_tiles": res["detail"]["addressed_tiles_count"],
                "unique_blobs": res["detail"]["tile_contents_count"],
            },
            "cell_inventory_summary": qa["cell_inventory_summary"],
            "excluded_non_mllw_count": len(qa["excluded_non_mllw_cells"]),
            "overlap_verification": qa["overlap_verification"],
            "samples_count": len(qa["samples"]),
        }
        print(json.dumps(summary, indent=2))
        return 0

    if args.command == "verify":
        manifest_arg = (
            args.manifest
            if args.manifest is not None
            else (MANIFEST_PATH if MANIFEST_PATH.is_file() else None)
        )
        results: dict[str, object] = {}
        all_ok = True
        if args.shoals_archive is not None:
            s_res = verify_pmtiles(
                args.shoals_archive,
                manifest_path=manifest_arg,
                expected_minzoom=SHOALS_MINZOOM,
                expected_maxzoom=SHOALS_MAXZOOM,
                required_layers=SHOALS_LAYERS,
                expected_bounds=NE_BOUNDS,
                sample_tiles=[lonlat_to_zxy(PROVINCETOWN_LON, PROVINCETOWN_LAT, 8)],
            )
            results["shoals"] = s_res
            all_ok = all_ok and bool(s_res.get("ok"))
        if args.detail_archive is not None:
            d_res = verify_pmtiles(
                args.detail_archive,
                manifest_path=manifest_arg,
                expected_minzoom=DETAIL_MINZOOM,
                expected_maxzoom=DETAIL_MAXZOOM,
                required_layers=DETAIL_LAYERS,
                expected_bounds=NE_BOUNDS,
                sample_tiles=[
                    lonlat_to_zxy(PROVINCETOWN_LON, PROVINCETOWN_LAT, 12),
                    lonlat_to_zxy(PROVINCETOWN_LON, PROVINCETOWN_LAT, 14),
                ],
            )
            results["detail"] = d_res
            all_ok = all_ok and bool(d_res.get("ok"))
        if not results:
            parser.error("Provide at least one of --shoals-archive or --detail-archive")
        print(json.dumps({"ok": all_ok, **results}, indent=2))
        return 0 if all_ok else 1

    if args.command == "qa":
        qa_doc = json.loads(args.qa_report.read_text(encoding="utf-8"))
        summary = {
            "scale_priority": qa_doc.get("scale_priority"),
            "duplicate_count": qa_doc.get("duplicate_count"),
            "duplicate_depth_areas": qa_doc.get("duplicate_depth_areas"),
            "duplicate_soundings": qa_doc.get("duplicate_soundings"),
            "excluded_non_mllw_cells": qa_doc.get("excluded_non_mllw_cells"),
            "overlap_verification": qa_doc.get("overlap_verification"),
            "samples_count": len(qa_doc.get("samples", [])),
        }
        print(json.dumps(summary, indent=2))
        return 0 if qa_doc.get("duplicate_count") == 0 else 1

    if args.command == "manifest":
        mf_doc = json.loads(args.manifest.read_text(encoding="utf-8"))
        summary = {
            "manifest_id": mf_doc.get("manifest_id"),
            "edition": mf_doc.get("edition"),
            "assets": [
                {
                    "id": a.get("id"),
                    "minzoom": a.get("minzoom"),
                    "maxzoom": a.get("maxzoom"),
                    "units": a.get("units"),
                    "vertical_datum": a.get("vertical_datum"),
                    "size_bytes": a.get("size_bytes"),
                    "sha256": a.get("sha256"),
                    "source_editions_count": len(a.get("source_editions", [])),
                }
                for a in mf_doc.get("assets", [])
            ],
        }
        print(json.dumps(summary, indent=2))
        return 0

    return 2


if __name__ == "__main__":
    raise SystemExit(main())
