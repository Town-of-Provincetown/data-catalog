"""Unit and integration tests for #195 NOAA ENC shoals and detailed nautical layers.

Pure-stdlib + ``scripts/catalog/requirements.txt`` compatible at import time so every
deduplication, datum-filtering, raw-meter hygiene, verifier corruption, QA report, and
#191 manifest validation test runs in CI's catalog venv, while full MVT/PMTiles
compilation round-trip tests additionally execute when build wheels are installed.
"""

from __future__ import annotations

import copy
import dataclasses
import gzip
import importlib.util
import inspect
import json
import math
import os
import re
import subprocess
import sys
import tempfile
import unittest
import zlib
from pathlib import Path

from maps.builders.global_basemap._tiles import (
    lonlat_to_3857,
    lonlat_to_zxy,
    read_pmtiles_tile,
    sha256_file,
)
from maps.builders.noaa_enc import (
    BUILDER_DIR,
    DETAIL_ASSET_ID,
    DETAIL_FILENAME,
    DETAIL_LAYER_ZOOMS,
    DETAIL_LAYERS,
    DETAIL_MAXZOOM,
    DETAIL_MINZOOM,
    MANIFEST_PATH,
    NE_BOUNDS,
    PROVINCETOWN_LAT,
    PROVINCETOWN_LON,
    QA_REPORT_PATH,
    REQUIRED_DUNI_METERS,
    REQUIRED_SDAT_MLLW,
    SCALE_PRIORITY,
    SHOALS_ASSET_ID,
    SHOALS_FILENAME,
    SHOALS_LAYERS,
    SHOALS_MAXZOOM,
    SHOALS_MINZOOM,
    SOURCES_PATH,
    VERTICAL_DATUM,
    EncCellRecord,
    build_noaa_enc_manifest,
    clean_s57_properties,
    deduplicate_scale_bands,
    filter_mllw_cells,
    load_sources,
    normalize_s57_date,
    validate_pmtiles,
    verify_pmtiles,
)
from maps.builders.noaa_enc.build import (
    _clip_feature_to_band,
    _compile_layer_map_to_pmtiles,
    _encode_mvt_tile_fast,
    _project_geom_4326_to_3857,
    _thin_tile_soundings,
)
from maps.server.pmtiles import (
    HEADER_SIZE,
    Compression,
    PMTilesHeader,
    TileType,
    build_pmtiles_v3,
    decode_directory,
    encode_varint,
)
from maps.validate import validate_manifest_file

REPO_ROOT = Path(__file__).resolve().parents[2]
_HAS_BUILD_WHEELS = (
    importlib.util.find_spec("pmtiles") is not None
    and importlib.util.find_spec("mapbox_vector_tile") is not None
)


def _pb_bytes(field_num: int, payload: bytes) -> bytes:
    return encode_varint((field_num << 3) | 2) + encode_varint(len(payload)) + payload


def _pb_varint(field_num: int, value: int) -> bytes:
    return encode_varint((field_num << 3) | 0) + encode_varint(value)


def _make_mvt_tile(layers: tuple[str, ...], tag: str) -> bytes:
    out = []
    for name in layers:
        body = (
            _pb_varint(15, 2)
            + _pb_bytes(1, name.encode("utf-8"))
            + _pb_varint(5, 4096)
            + _pb_bytes(3, f"{tag}:{name}".encode("utf-8"))
        )
        out.append(_pb_bytes(3, body))
    return b"".join(out)


class NoaaEncHygieneAndContractTests(unittest.TestCase):
    """Verify namespace invariants, verifier API, sources pin, and zero PierKeeper leakage."""

    def test_namespace_invariants_and_verifier_signature(self) -> None:
        self.assertFalse((REPO_ROOT / "maps" / "builders" / "__init__.py").exists())
        self.assertFalse((REPO_ROOT / "tests" / "maps" / "__init__.py").exists())
        self.assertIs(validate_pmtiles, verify_pmtiles)
        sig = inspect.signature(verify_pmtiles)
        for param in ("path", "expected_sha256", "manifest_path"):
            self.assertIn(param, sig.parameters)

    def test_zero_pierkeeper_and_no_local_paths_in_builder_tree(self) -> None:
        local_path_re = re.compile(
            "(" + "/" + "home/|" + "/" + "Users/|" + "/" + "Volumes/|" + "/" + "tmp/)"
        )
        for file_path in sorted(BUILDER_DIR.rglob("*")):
            if (
                not file_path.is_file()
                or "__pycache__" in file_path.parts
                or file_path.suffix == ".pyc"
            ):
                continue
            text = file_path.read_text(encoding="utf-8")
            self.assertNotIn(
                "pierkeeper",
                text.lower(),
                f"Forbidden 'pierkeeper' reference found in {file_path}",
            )
            if file_path.suffix == ".json":
                self.assertIsNone(
                    local_path_re.search(text),
                    f"Private/local filesystem path leaked into {file_path}",
                )

    def test_sources_json_pins_all_five_state_archives_and_catalog(self) -> None:
        sources = load_sources(SOURCES_PATH)
        self.assertEqual(sources["scale_priority"], ["US6", "US5", "US4"])
        self.assertEqual(sources["required_sdat_code"], REQUIRED_SDAT_MLLW)
        self.assertEqual(sources["required_duni_code"], REQUIRED_DUNI_METERS)
        states = {entry["state"]: entry for entry in sources["state_archives"]}
        self.assertEqual(set(states.keys()), {"ME", "NH", "MA", "RI", "CT"})
        for st, entry in states.items():
            self.assertTrue(entry["url"].startswith("https://charts.noaa.gov/ENCs/"))
            self.assertRegex(entry["sha256"], r"^[0-9a-f]{64}$")
            self.assertGreater(entry["size_bytes"], 0)
            self.assertGreater(entry["cell_count"], 0, f"Missing cell_count for {st}")
        cat = sources["catalog_metadata"]
        self.assertEqual(cat["url"], "https://charts.noaa.gov/ENCs/ENCProdCat.xml")
        self.assertRegex(cat["sha256"], r"^[0-9a-f]{64}$")


class MllwDatumAndAttributeHygieneTests(unittest.TestCase):
    """Verify strict MLLW datum filtering and raw-meter S-57 attribute sanitization."""

    def test_filter_mllw_cells_excludes_local_datum_and_non_meters(self) -> None:
        records = [
            EncCellRecord(
                cell_id="US5MA1LQ",
                dsnm="US5MA1LQ.000",
                scale_band="US5",
                source_zip="MA_ENCs.zip",
                edition="4",
                update="0",
                uadt="2026-09-01",
                isdt="2026-09-01",
                updated_at="2026-09-01",
                cscl=22000,
                sdat=12,
                duni=1,
            ),
            EncCellRecord(
                cell_id="US5BOSDB",
                dsnm="US5BOSDB.000",
                scale_band="US5",
                source_zip="MA_ENCs.zip",
                edition="3",
                update="0",
                uadt="2025-02-25",
                isdt="2025-02-25",
                updated_at="2025-02-25",
                cscl=12000,
                sdat=24,  # Local datum (Mystic River)
                duni=1,
            ),
            EncCellRecord(
                cell_id="US5TESTX",
                dsnm="US5TESTX.000",
                scale_band="US5",
                source_zip="MA_ENCs.zip",
                edition="1",
                update="0",
                uadt="2026-01-01",
                isdt="2026-01-01",
                updated_at="2026-01-01",
                cscl=20000,
                sdat=12,
                duni=2,  # Non-meter units
            ),
        ]
        included, excluded = filter_mllw_cells(records)
        self.assertEqual([r.cell_id for r in included], ["US5MA1LQ"])
        self.assertEqual([e["cell_id"] for e in excluded], ["US5BOSDB", "US5TESTX"])
        self.assertIn("DSPM_SDAT=24", excluded[0]["reason"])
        self.assertIn("DSPM_DUNI=2", excluded[1]["reason"])

    def test_clean_s57_properties_preserves_raw_meters_and_strips_non_finite(self) -> None:
        # SOUNDG coalesces DEPTH -> VALSOU in raw meters (never converted to feet!)
        self.assertEqual(
            clean_s57_properties("soundg", {"VALSOU": None, "DEPTH": 12.8}),
            {"VALSOU": 12.8},
        )
        self.assertEqual(
            clean_s57_properties("soundg", {"VALSOU": 4.2, "DEPTH": 9.9}),
            {"VALSOU": 4.2},
        )
        self.assertEqual(
            clean_s57_properties("soundg", {"VALSOU": float("nan"), "DEPTH": float("inf")}),
            {},
        )
        # DEPARE strips NaN while preserving negative drying heights & finite meters
        self.assertEqual(
            clean_s57_properties("depare", {"DRVAL1": -2.8, "DRVAL2": 0.0, "EXTRA": 1}),
            {"DRVAL1": -2.8, "DRVAL2": 0.0},
        )
        self.assertEqual(
            clean_s57_properties("depare", {"DRVAL1": float("nan"), "DRVAL2": 5.0}),
            {"DRVAL2": 5.0},
        )
        # DRGARE preserves DRVAL1, DRVAL2, OBJNAM
        self.assertEqual(
            clean_s57_properties(
                "drgare",
                {"DRVAL1": 9.9, "DRVAL2": float("nan"), "OBJNAM": "  Buzzards Bay Channel  "},
            ),
            {"DRVAL1": 9.9, "OBJNAM": "Buzzards Bay Channel"},
        )
        # DEPCNT preserves raw meter VALDCO
        self.assertEqual(clean_s57_properties("depcnt", {"VALDCO": 10.0}), {"VALDCO": 10.0})
        # SBDARE normalizes list/array NATSUR codes into comma-separated string
        self.assertEqual(
            clean_s57_properties("sbdare", {"NATSUR": ["1", "4"]}),
            {"NATSUR": "1,4"},
        )
        self.assertEqual(clean_s57_properties("sbdare", {"NATSUR": "4"}), {"NATSUR": "4"})
        # Shoals strips all attributes
        self.assertEqual(clean_s57_properties("shoals", {"DRVAL1": 0.0, "DRVAL2": 2.0}), {})

    def test_normalize_s57_date(self) -> None:
        self.assertEqual(normalize_s57_date("20260901"), "2026-09-01")
        self.assertEqual(normalize_s57_date("2026-03-12"), "2026-03-12")
        self.assertIsNone(normalize_s57_date(""))
        self.assertIsNone(normalize_s57_date(None))


class ScaleBandDeduplicationTests(unittest.TestCase):
    """Verify exact US6 > US5 > US4 set-difference clipping and shoalest sounding thinning."""

    def test_deduplicate_scale_bands_exact_us6_gt_us5_gt_us4_precedence(self) -> None:
        from shapely.geometry import Point, box
        from shapely.prepared import prep

        bbox = box(-71.0, 41.5, -69.5, 42.5)
        fp_6 = box(-70.20, 42.04, -70.18, 42.06)
        fp_5 = box(-70.25, 42.00, -70.10, 42.10)  # completely covers fp_6
        fp_4 = box(-70.50, 41.80, -69.80, 42.30)  # completely covers fp_5 and fp_6

        res = deduplicate_scale_bands(
            bbox,
            {"US6": [fp_6], "US5": [fp_5], "US4": [fp_4]},
            priority=SCALE_PRIORITY,
        )
        self.assertEqual(res["priority"], ["US6", "US5", "US4"])
        self.assertEqual(res["residual_overlaps"]["US6"], 0.0)
        self.assertEqual(res["residual_overlaps"]["US5"], 0.0)
        self.assertEqual(res["residual_overlaps"]["US4"], 0.0)

        clip_6 = res["clip_masks"]["US6"]
        clip_5 = res["clip_masks"]["US5"]
        clip_4 = res["clip_masks"]["US4"]

        # US5 clipped by US6 leaves zero residual overlap with US6
        us5_eff = fp_5.intersection(clip_5)
        self.assertAlmostEqual(us5_eff.intersection(fp_6).area, 0.0, places=12)
        self.assertAlmostEqual(us5_eff.area, fp_5.area - fp_6.area, places=12)

        # US4 clipped by (US6 U US5) leaves zero residual overlap with either US5 or US6
        us4_eff = fp_4.intersection(clip_4)
        self.assertAlmostEqual(us4_eff.intersection(fp_5).area, 0.0, places=12)
        self.assertAlmostEqual(us4_eff.intersection(fp_6).area, 0.0, places=12)
        self.assertAlmostEqual(us4_eff.area, fp_4.area - fp_5.area, places=12)

        # Point right on the shared US5/US4 border is owned strictly by US5 (never duplicated!)
        border_pt = Point(-70.10, 42.05)
        kept_in_us5 = _clip_feature_to_band(
            border_pt,
            local_clip=clip_5,
            prep_local_clip=prep(clip_5),
            prep_local_higher=prep(res["higher_unions"]["US5"]),
        )
        kept_in_us4 = _clip_feature_to_band(
            border_pt,
            local_clip=clip_4,
            prep_local_clip=prep(clip_4),
            prep_local_higher=prep(res["higher_unions"]["US4"]),
        )
        self.assertEqual(len(kept_in_us5), 1)
        self.assertEqual(len(kept_in_us4), 0)

        # Interior US6 point kept ONLY in US6
        inner_pt = Point(-70.19, 42.05)
        self.assertEqual(
            len(_clip_feature_to_band(inner_pt, local_clip=clip_6, prep_local_clip=prep(clip_6), prep_local_higher=None)),
            1,
        )
        self.assertEqual(
            len(
                _clip_feature_to_band(
                    inner_pt,
                    local_clip=clip_5,
                    prep_local_clip=prep(clip_5),
                    prep_local_higher=prep(res["higher_unions"]["US5"]),
                )
            ),
            0,
        )

    def test_thin_tile_soundings_preserves_shoalest_per_grid_cell(self) -> None:
        from shapely.geometry import Point

        feats = [
            (Point(10.0, 10.0), {"VALSOU": 14.5}),
            (Point(12.0, 11.0), {"VALSOU": 2.3}),  # shoalest in cell (0, 0)
            (Point(15.0, 14.0), {"VALSOU": 8.0}),
            (Point(90.0, 90.0), {"VALSOU": 19.1}),  # distinct cell
        ]
        thinned = _thin_tile_soundings(feats, left=0.0, bottom=0.0, tile_width=100.0, grid_n=4)
        depths = sorted(p["VALSOU"] for _, p in thinned)
        self.assertEqual(depths, [2.3, 19.1])


class ManifestQaReportAndVerifierTests(unittest.TestCase):
    """Validate committed manifest.json, qa_report.json, z9->z10 handoff, and verifier rejections."""

    def test_committed_manifest_passes_191_and_exact_enc_contracts(self) -> None:
        self.assertTrue(MANIFEST_PATH.is_file(), f"Missing {MANIFEST_PATH}")
        errors = validate_manifest_file(MANIFEST_PATH, catalog_root=REPO_ROOT)
        self.assertEqual(errors, [], f"NOAA ENC manifest failed #191 validation: {errors}")

        doc = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))
        assets = {a["id"]: a for a in doc["assets"]}
        self.assertEqual(set(assets.keys()), {SHOALS_ASSET_ID, DETAIL_ASSET_ID})

        shoals = assets[SHOALS_ASSET_ID]
        detail = assets[DETAIL_ASSET_ID]

        # Exact z0-9 -> z10-14 handoff (0 gap, 0 overlap)
        self.assertEqual((shoals["minzoom"], shoals["maxzoom"]), (0, 9))
        self.assertEqual((detail["minzoom"], detail["maxzoom"]), (10, 14))
        self.assertEqual(shoals["source_layers"], list(SHOALS_LAYERS))
        self.assertEqual(detail["source_layers"], list(DETAIL_LAYERS))

        cell_re = re.compile(r"^US[1-6][A-Z0-9]{4,}$")
        for asset in (shoals, detail):
            self.assertEqual(asset["quantity"], "bathymetry")
            self.assertIs(asset["contains_elevation_or_depth"], True)
            self.assertEqual(asset["units"], "m")
            self.assertIsNone(asset["nodata"])
            # Exact 4-key vertical_datum equality
            self.assertEqual(
                asset["vertical_datum"],
                {"datum": "MLLW", "epoch": "1983-2001", "units": "m", "positive": "down"},
            )
            self.assertEqual(
                asset["parents"],
                [{"id": "basemap.nautical", "edition": "2026-12-14.1"}],
            )
            self.assertIn("not for navigation", asset["rights"]["display_warning"].lower())
            self.assertIn("noaa", asset["rights"]["attribution"].lower())
            self.assertGreater(len(asset["source_editions"]), 0)
            for se in asset["source_editions"]:
                self.assertRegex(se["id"], cell_re)
                self.assertTrue(se.get("edition"))
                self.assertTrue(se.get("updated_at"))
                # Non-MLLW US5BOSDB must NEVER appear in compiled source_editions!
                self.assertNotEqual(se["id"], "US5BOSDB")

        # Negative test: stripping vertical_datum MUST be rejected by #191 validator
        mutated = copy.deepcopy(doc)
        mutated["assets"][0].pop("vertical_datum", None)
        with tempfile.TemporaryDirectory(prefix="test_195_neg_") as tmp:
            bad_mf = Path(tmp) / "bad_manifest.json"
            bad_mf.write_text(json.dumps(mutated, indent=2), encoding="utf-8")
            bad_errors = validate_manifest_file(bad_mf, catalog_root=REPO_ROOT)
            self.assertGreater(len(bad_errors), 0, "Manifest missing vertical_datum must be rejected")

    def test_committed_qa_report_records_zero_duplicates_mllw_exclusion_and_ptown_samples(self) -> None:
        self.assertTrue(QA_REPORT_PATH.is_file(), f"Missing {QA_REPORT_PATH}")
        qa = json.loads(QA_REPORT_PATH.read_text(encoding="utf-8"))

        # Must NOT masquerade as a manifest file
        self.assertNotIn("schema_version", qa)
        self.assertNotIn("assets", qa)

        self.assertEqual(qa["scale_priority"], ["US6", "US5", "US4"])
        self.assertEqual(qa["duplicate_count"], 0)
        self.assertEqual(qa["duplicate_depth_areas"], 0)
        self.assertEqual(qa["duplicate_soundings"], 0)

        # Verify US5BOSDB (DSPM_SDAT=24) exclusion is explicitly audited
        excluded_ids = {c["cell_id"]: c for c in qa["excluded_non_mllw_cells"]}
        self.assertIn("US5BOSDB", excluded_ids)
        self.assertEqual(excluded_ids["US5BOSDB"]["sdat"], 24)

        # Verify zero residual overlap for US5MA1LQ/US4MA1GF, US6ME56M/US5, and empirical audit
        ov = qa["overlap_verification"]
        self.assertEqual(ov["US5MA1LQ_over_US4MA1GF"]["post_clip_overlap_deg2"], 0.0)
        self.assertGreater(ov["US5MA1LQ_over_US4MA1GF"]["raw_overlap_deg2"], 0.0)
        self.assertEqual(ov["US6ME56M_over_US5"]["post_clip_overlap_deg2"], 0.0)
        self.assertGreater(ov["US6ME56M_over_US5"]["raw_overlap_deg2"], 0.0)
        emp = ov["empirical_feature_audit"]
        self.assertGreater(emp["audited_depare_features"], 0)
        self.assertGreater(emp["audited_soundg_features"], 0)
        self.assertEqual(emp["cross_band_depare_overlaps"], 0)
        self.assertEqual(emp["zone_pairwise_depare_overlaps"], 0)
        self.assertEqual(emp["cross_band_soundg_overlaps"], 0)
        self.assertEqual(emp["cross_cell_duplicate_soundings"], 0)

        # Verify real Provincetown Harbor US5MA1LQ samples in raw meters [-5.0, 60.0]
        samples = qa["samples"]
        self.assertGreater(len(samples), 0)
        seen_keys: set[str] = set()
        for item in samples:
            self.assertEqual(item["cell_id"], "US5MA1LQ")
            props = item["properties"]
            for k in ("VALSOU", "DRVAL1", "DRVAL2", "VALDCO"):
                if k in props and props[k] is not None:
                    val = float(props[k])
                    self.assertTrue(math.isfinite(val))
                    self.assertGreaterEqual(val, -5.0)
                    self.assertLessEqual(val, 60.0)
                    seen_keys.add(k)
            if "NATSUR" in props:
                seen_keys.add("NATSUR")
        for req_key in ("VALSOU", "DRVAL1", "DRVAL2", "VALDCO", "NATSUR"):
            self.assertIn(req_key, seen_keys)

        # Verify decoded real-tile checks recorded in QA report
        av = qa["archive_verification"]
        self.assertTrue(av["shoals"]["provincetown_z8"]["present"])
        self.assertIn("shoals", av["shoals"]["provincetown_z8"]["layers"])
        self.assertTrue(av["detail"]["provincetown_z12"]["present"])
        self.assertTrue(av["detail"]["provincetown_z14"]["present"])
        self.assertTrue(av["detail"]["drgare_tile_check"]["present"])
        self.assertIn("drgare", av["detail"]["drgare_tile_check"]["layers"])
        self.assertTrue(
            any(
                chk.get("present") and "sndwav" in chk.get("layers", {})
                for chk in av["detail"]["sndwav_tile_checks"]
            ),
            "Expected at least one decoded z14 tile containing real SNDWAV features",
        )

    def test_verify_pmtiles_accepts_valid_enc_archives_and_rejects_corruption(self) -> None:
        ptown_z0 = (0, 0, 0)
        ptown_z8 = lonlat_to_zxy(PROVINCETOWN_LON, PROVINCETOWN_LAT, 8)
        ptown_z9 = lonlat_to_zxy(PROVINCETOWN_LON, PROVINCETOWN_LAT, 9)
        ptown_z10 = lonlat_to_zxy(PROVINCETOWN_LON, PROVINCETOWN_LAT, 10)
        ptown_z12 = lonlat_to_zxy(PROVINCETOWN_LON, PROVINCETOWN_LAT, 12)
        ptown_z14 = lonlat_to_zxy(PROVINCETOWN_LON, PROVINCETOWN_LAT, 14)

        shoals_raw = build_pmtiles_v3(
            {
                ptown_z0: _make_mvt_tile(SHOALS_LAYERS, "s0"),
                ptown_z8: _make_mvt_tile(SHOALS_LAYERS, "s8"),
                ptown_z9: _make_mvt_tile(SHOALS_LAYERS, "s9"),
            },
            metadata={
                "name": "Fixture Shoals",
                "units": "m",
                "vertical_datum": VERTICAL_DATUM,
                "vector_layers": [{"id": "shoals", "minzoom": 0, "maxzoom": 9, "fields": {}}],
            },
            bounds=NE_BOUNDS,
            center=(PROVINCETOWN_LON, PROVINCETOWN_LAT, 8),
            tile_type=TileType.MVT,
            internal_compression=Compression.GZIP,
            tile_compression=Compression.GZIP,
        )
        detail_raw = build_pmtiles_v3(
            {
                ptown_z10: _make_mvt_tile(("depare", "drgare"), "d10"),
                ptown_z12: _make_mvt_tile(("depare", "drgare", "depcnt", "sndwav", "soundg"), "d12"),
                ptown_z14: _make_mvt_tile(DETAIL_LAYERS, "d14"),
            },
            metadata={
                "name": "Fixture Detail",
                "units": "m",
                "vertical_datum": VERTICAL_DATUM,
                "vector_layers": [
                    {"id": lyr, "minzoom": DETAIL_LAYER_ZOOMS[lyr][0], "maxzoom": 14, "fields": {}}
                    for lyr in DETAIL_LAYERS
                ],
            },
            bounds=NE_BOUNDS,
            center=(PROVINCETOWN_LON, PROVINCETOWN_LAT, 12),
            tile_type=TileType.MVT,
            internal_compression=Compression.GZIP,
            tile_compression=Compression.GZIP,
        )

        with tempfile.TemporaryDirectory(prefix="test_195_ver_") as tmp:
            troot = Path(tmp)
            s_path = troot / SHOALS_FILENAME
            d_path = troot / DETAIL_FILENAME
            s_path.write_bytes(shoals_raw)
            d_path.write_bytes(detail_raw)

            s_sha = sha256_file(s_path)
            d_sha = sha256_file(d_path)
            sample_se = [
                {
                    "id": "US5MA1LQ",
                    "provider": "NOAA Office of Coast Survey",
                    "source": "MA_ENCs.zip",
                    "edition": "4",
                    "updated_at": "2026-09-01",
                    "scale_band": "US5",
                }
            ]
            mf_doc = build_noaa_enc_manifest(
                shoals_sha256=s_sha,
                shoals_size_bytes=len(shoals_raw),
                detail_sha256=d_sha,
                detail_size_bytes=len(detail_raw),
                shoals_source_editions=sample_se,
                detail_source_editions=sample_se,
            )
            mf_path = troot / "manifest.json"
            mf_path.write_text(json.dumps(mf_doc, indent=2), encoding="utf-8")

            ok_s = verify_pmtiles(
                s_path,
                expected_sha256=s_sha,
                manifest_path=mf_path,
                expected_minzoom=SHOALS_MINZOOM,
                expected_maxzoom=SHOALS_MAXZOOM,
                required_layers=SHOALS_LAYERS,
                sample_tiles=[ptown_z8],
            )
            self.assertTrue(ok_s["ok"], str(ok_s))

            ok_d = verify_pmtiles(
                d_path,
                expected_sha256=d_sha,
                manifest_path=mf_path,
                expected_minzoom=DETAIL_MINZOOM,
                expected_maxzoom=DETAIL_MAXZOOM,
                required_layers=DETAIL_LAYERS,
                sample_tiles=[ptown_z12, ptown_z14],
            )
            self.assertTrue(ok_d["ok"], str(ok_d))

            # Truncated & bit-flipped rejection
            trunc_path = troot / "truncated.pmtiles"
            trunc_path.write_bytes(detail_raw[:80])
            self.assertFalse(verify_pmtiles(trunc_path)["ok"])

            corrupt_path = troot / "corrupt.pmtiles"
            corrupt_path.write_bytes(detail_raw[:-1] + bytes([detail_raw[-1] ^ 0xFF]))
            self.assertFalse(verify_pmtiles(corrupt_path)["ok"])

    @staticmethod
    def _flip_deflate_for_zlib_error(raw: bytes, offset: int, length: int) -> bytes:
        """Flip an interior GZIP deflate byte so raw gzip.decompress raises zlib.error."""
        blob = raw[offset : offset + length]
        for idx in range(10, max(10, length - 8)):
            mutated = blob[:idx] + bytes([blob[idx] ^ 0xFF]) + blob[idx + 1 :]
            try:
                gzip.decompress(mutated)
            except zlib.error:
                return raw[:offset] + mutated + raw[offset + length :]
            except OSError:
                continue
        raise AssertionError(f"Could not trigger zlib.error inside gzip slice [{offset}, {offset + length})")

    def test_verify_and_cli_reject_interior_deflate_bitflips_without_zlib_crash(self) -> None:
        ptown_z8 = lonlat_to_zxy(PROVINCETOWN_LON, PROVINCETOWN_LAT, 8)
        tiles: dict[tuple[int, int, int], bytes] = {
            (0, 0, 0): _make_mvt_tile(SHOALS_LAYERS, "shoals_z0_" + ("x" * 256)),
            ptown_z8: _make_mvt_tile(SHOALS_LAYERS, "shoals_z8_" + ("y" * 256)),
        }
        # Populate enough entries so root_dir has a multi-block deflate payload.
        for dx in range(-3, 4):
            for dy in range(-3, 4):
                coord = (9, ptown_z8[1] * 2 + dx, ptown_z8[2] * 2 + dy)
                tiles.setdefault(coord, _make_mvt_tile(SHOALS_LAYERS, f"s9_{dx}_{dy}_" + ("z" * 128)))
        raw = build_pmtiles_v3(
            tiles,
            metadata={
                "name": "Fixture ENC Shoals Deflate Audit",
                "description": (
                    "Deterministic shoals PMTiles fixture with multi-entry directory and rich metadata "
                    "to test interior GZIP deflate bit-flip rejection without zlib.error tracebacks."
                ),
                "units": "m",
                "vertical_datum": VERTICAL_DATUM,
                "vector_layers": [{"id": "shoals", "minzoom": 0, "maxzoom": 9, "fields": {}}],
            },
            bounds=NE_BOUNDS,
            center=(PROVINCETOWN_LON, PROVINCETOWN_LAT, 8),
            tile_type=TileType.MVT,
            internal_compression=Compression.GZIP,
            tile_compression=Compression.GZIP,
        )
        hdr = PMTilesHeader.unpack(raw[:HEADER_SIZE])
        root_entries = decode_directory(
            raw[hdr.root_dir_offset : hdr.root_dir_offset + hdr.root_dir_length],
            compression=hdr.internal_compression,
        )
        first_tile = next(e for e in root_entries if e.run_length > 0)
        sections = (
            ("root_dir", hdr.root_dir_offset, hdr.root_dir_length),
            ("metadata", hdr.metadata_offset, hdr.metadata_length),
            ("tile_data", hdr.tile_data_offset + first_tile.offset, first_tile.length),
        )
        env = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1"}
        with tempfile.TemporaryDirectory(prefix="test_195_zlib_") as tmp:
            troot = Path(tmp)
            for label, off, length in sections:
                mutated = self._flip_deflate_for_zlib_error(raw, off, length)
                bad_pm = troot / f"shoals_bad_{label}.pmtiles"
                bad_pm.write_bytes(mutated)

                res = verify_pmtiles(bad_pm)
                self.assertFalse(res["ok"], f"{label} interior bit-flip accepted: {res}")
                with self.assertRaises(ValueError, msg=f"{label} strict=True must raise ValueError, not zlib.error"):
                    verify_pmtiles(bad_pm, strict=True)

                proc = subprocess.run(
                    [
                        sys.executable,
                        "-B",
                        "-m",
                        "maps.builders.noaa_enc",
                        "verify",
                        "--shoals-archive",
                        str(bad_pm),
                    ],
                    cwd=REPO_ROOT,
                    env=env,
                    capture_output=True,
                    text=True,
                    check=False,
                )
                self.assertNotEqual(proc.returncode, 0, f"CLI accepted {label} bit-flip: {proc.stdout}")
                self.assertNotIn("Traceback", proc.stderr, f"CLI crashed with traceback on {label}: {proc.stderr}")
                payload = json.loads(proc.stdout)
                self.assertFalse(payload["ok"])
                self.assertFalse(payload["shoals"]["ok"])

    def test_verify_pmtiles_rejects_injected_pierkeeper_metadata_with_matching_sha(self) -> None:
        ptown_z0 = (0, 0, 0)
        ptown_z9 = lonlat_to_zxy(PROVINCETOWN_LON, PROVINCETOWN_LAT, 9)
        pk_raw = build_pmtiles_v3(
            {
                ptown_z0: _make_mvt_tile(SHOALS_LAYERS, "s0"),
                ptown_z9: _make_mvt_tile(SHOALS_LAYERS, "s9"),
            },
            metadata={
                "name": "Fixture Shoals",
                "attribution": "PierKeeper unauthorized copy",
                "units": "m",
                "vertical_datum": VERTICAL_DATUM,
                "vector_layers": [{"id": "shoals", "minzoom": 0, "maxzoom": 9, "fields": {}}],
            },
            bounds=NE_BOUNDS,
            center=(PROVINCETOWN_LON, PROVINCETOWN_LAT, 8),
            tile_type=TileType.MVT,
            internal_compression=Compression.GZIP,
            tile_compression=Compression.GZIP,
        )
        with tempfile.TemporaryDirectory(prefix="test_195_pk_") as tmp:
            pm = Path(tmp) / SHOALS_FILENAME
            pm.write_bytes(pk_raw)
            sha = sha256_file(pm)

            res_sha = verify_pmtiles(
                pm,
                expected_sha256=sha,
                expected_minzoom=SHOALS_MINZOOM,
                expected_maxzoom=SHOALS_MAXZOOM,
                required_layers=SHOALS_LAYERS,
                expected_bounds=NE_BOUNDS,
            )
            self.assertFalse(res_sha["ok"])
            self.assertIn("pierkeeper", res_sha["error"].lower())

            res_nosha = verify_pmtiles(pm)
            self.assertFalse(res_nosha["ok"])
            self.assertIn("pierkeeper", res_nosha["error"].lower())

    def test_verify_pmtiles_rejects_lying_header_z10_in_shoals_and_z9_in_detail(self) -> None:
        ptown_z0 = (0, 0, 0)
        ptown_z9 = lonlat_to_zxy(PROVINCETOWN_LON, PROVINCETOWN_LAT, 9)
        ptown_z10 = lonlat_to_zxy(PROVINCETOWN_LON, PROVINCETOWN_LAT, 10)
        ptown_z14 = lonlat_to_zxy(PROVINCETOWN_LON, PROVINCETOWN_LAT, 14)

        # Sneaky shoals archive containing a z10 tile but claiming max_zoom=9 in header.
        shoals_with_z10 = build_pmtiles_v3(
            {
                ptown_z0: _make_mvt_tile(SHOALS_LAYERS, "s0"),
                ptown_z9: _make_mvt_tile(SHOALS_LAYERS, "s9"),
                ptown_z10: _make_mvt_tile(SHOALS_LAYERS, "sneaky_s10"),
            },
            metadata={
                "name": "Sneaky Shoals",
                "units": "m",
                "vertical_datum": VERTICAL_DATUM,
                "vector_layers": [{"id": "shoals", "minzoom": 0, "maxzoom": 9, "fields": {}}],
            },
            bounds=NE_BOUNDS,
            center=(PROVINCETOWN_LON, PROVINCETOWN_LAT, 8),
            tile_type=TileType.MVT,
            internal_compression=Compression.GZIP,
            tile_compression=Compression.GZIP,
        )
        s_hdr = PMTilesHeader.unpack(shoals_with_z10[:HEADER_SIZE])
        lying_shoals = dataclasses.replace(s_hdr, min_zoom=0, max_zoom=9).pack() + shoals_with_z10[HEADER_SIZE:]

        # Sneaky detail archive containing a z9 tile but claiming min_zoom=10 in header.
        detail_with_z9 = build_pmtiles_v3(
            {
                ptown_z9: _make_mvt_tile(DETAIL_LAYERS, "sneaky_d9"),
                ptown_z10: _make_mvt_tile(DETAIL_LAYERS, "d10"),
                ptown_z14: _make_mvt_tile(DETAIL_LAYERS, "d14"),
            },
            metadata={
                "name": "Sneaky Detail",
                "units": "m",
                "vertical_datum": VERTICAL_DATUM,
                "vector_layers": [
                    {"id": lyr, "minzoom": DETAIL_LAYER_ZOOMS[lyr][0], "maxzoom": 14, "fields": {}}
                    for lyr in DETAIL_LAYERS
                ],
            },
            bounds=NE_BOUNDS,
            center=(PROVINCETOWN_LON, PROVINCETOWN_LAT, 12),
            tile_type=TileType.MVT,
            internal_compression=Compression.GZIP,
            tile_compression=Compression.GZIP,
        )
        d_hdr = PMTilesHeader.unpack(detail_with_z9[:HEADER_SIZE])
        lying_detail = dataclasses.replace(d_hdr, min_zoom=10, max_zoom=14).pack() + detail_with_z9[HEADER_SIZE:]

        with tempfile.TemporaryDirectory(prefix="test_195_lying_") as tmp:
            troot = Path(tmp)
            s_path = troot / SHOALS_FILENAME
            d_path = troot / DETAIL_FILENAME
            s_path.write_bytes(lying_shoals)
            d_path.write_bytes(lying_detail)

            s_sha = sha256_file(s_path)
            d_sha = sha256_file(d_path)

            res_s = verify_pmtiles(
                s_path,
                expected_sha256=s_sha,
                expected_minzoom=SHOALS_MINZOOM,
                expected_maxzoom=SHOALS_MAXZOOM,
                required_layers=SHOALS_LAYERS,
                expected_bounds=NE_BOUNDS,
            )
            self.assertFalse(res_s["ok"], f"Lying shoals with z10 tile accepted: {res_s}")
            self.assertIn("zoom", res_s["error"].lower())
            self.assertFalse(verify_pmtiles(s_path)["ok"])

            res_d = verify_pmtiles(
                d_path,
                expected_sha256=d_sha,
                expected_minzoom=DETAIL_MINZOOM,
                expected_maxzoom=DETAIL_MAXZOOM,
                required_layers=DETAIL_LAYERS,
                expected_bounds=NE_BOUNDS,
            )
            self.assertFalse(res_d["ok"], f"Lying detail with z9 tile accepted: {res_d}")
            self.assertIn("zoom", res_d["error"].lower())
            self.assertFalse(verify_pmtiles(d_path)["ok"])


@unittest.skipUnless(_HAS_BUILD_WHEELS, "Optional build wheels not installed in catalog venv")
class SyntheticEndToEndTileCompilationTests(unittest.TestCase):
    """Compile synthetic mixed-geometry nautical features into deterministic PMTiles v3."""

    def test_compile_mixed_sndwav_and_raw_meter_attributes_deterministically(self) -> None:
        import mapbox_vector_tile
        from shapely.geometry import LineString, Point, Polygon

        # Synthetic harbor features centered at Provincetown Harbor (-70.1843, 42.0510)
        lon, lat = PROVINCETOWN_LON, PROVINCETOWN_LAT
        depare_poly = _project_geom_4326_to_3857(
            Polygon([
                (lon - 0.005, lat - 0.004),
                (lon + 0.005, lat - 0.004),
                (lon + 0.005, lat + 0.004),
                (lon - 0.005, lat + 0.004),
            ])
        )
        drgare_poly = _project_geom_4326_to_3857(
            Polygon([
                (lon - 0.002, lat - 0.001),
                (lon + 0.002, lat - 0.001),
                (lon + 0.002, lat + 0.001),
                (lon - 0.002, lat + 0.001),
            ])
        )
        depcnt_line = _project_geom_4326_to_3857(
            LineString([(lon - 0.004, lat), (lon + 0.004, lat)])
        )
        sndwav_pt = _project_geom_4326_to_3857(Point(lon - 0.001, lat + 0.001))
        sndwav_line = _project_geom_4326_to_3857(
            LineString([(lon - 0.001, lat + 0.0005), (lon + 0.001, lat + 0.0005)])
        )
        sndwav_poly = _project_geom_4326_to_3857(
            Polygon([
                (lon + 0.001, lat + 0.001),
                (lon + 0.002, lat + 0.001),
                (lon + 0.002, lat + 0.002),
                (lon + 0.001, lat + 0.002),
            ])
        )
        soundg_pt = _project_geom_4326_to_3857(Point(lon, lat))
        sbdare_pt = _project_geom_4326_to_3857(Point(lon + 0.0005, lat - 0.0005))

        layer_map = {
            "depare": [(depare_poly, {"DRVAL1": 2.0, "DRVAL2": 5.0})],
            "drgare": [(drgare_poly, {"DRVAL1": 9.9, "OBJNAM": "Harbor Channel"})],
            "depcnt": [(depcnt_line, {"VALDCO": 5.0})],
            "sndwav": [(sndwav_pt, {}), (sndwav_line, {}), (sndwav_poly, {})],
            "soundg": [(soundg_pt, {"VALSOU": 3.7})],
            "sbdare": [(sbdare_pt, {"NATSUR": "1,4"})],
        }
        meta = {
            "name": "Synthetic ENC Test",
            "units": "m",
            "vertical_datum": VERTICAL_DATUM,
            "vector_layers": [
                {"id": lyr, "minzoom": DETAIL_LAYER_ZOOMS[lyr][0], "maxzoom": 14, "fields": {}}
                for lyr in DETAIL_LAYERS
            ],
        }

        with tempfile.TemporaryDirectory(prefix="test_195_synth_") as tmp:
            out1 = Path(tmp) / "run1.pmtiles"
            out2 = Path(tmp) / "run2.pmtiles"
            for out_p in (out1, out2):
                _compile_layer_map_to_pmtiles(
                    out_p,
                    layer_map,
                    ordered_layers=DETAIL_LAYERS,
                    layer_zooms=DETAIL_LAYER_ZOOMS,
                    simplify_by_z={10: 0.5, 11: 0.4, 12: 0.3, 13: 0.2, 14: 0.0},
                    soundg_grid_by_z={12: 16, 13: 32, 14: None},
                    metadata=meta,
                    bounds=NE_BOUNDS,
                    center=(lon, lat, 12),
                    min_zoom=10,
                    max_zoom=14,
                    workers=1,
                )

            # Bit-for-bit deterministic build
            self.assertEqual(sha256_file(out1), sha256_file(out2))

            ver = verify_pmtiles(
                out1,
                expected_minzoom=10,
                expected_maxzoom=14,
                required_layers=DETAIL_LAYERS,
                strict=True,
            )
            self.assertTrue(ver["ok"])

            z, x, y = lonlat_to_zxy(lon, lat, 14)
            mvt_bytes = read_pmtiles_tile(out1, z, x, y, decompress=True)
            self.assertIsNotNone(mvt_bytes)
            decoded = mapbox_vector_tile.decode(mvt_bytes)
            self.assertEqual(set(decoded.keys()), set(DETAIL_LAYERS))
            self.assertEqual(decoded["soundg"]["features"][0]["properties"], {"VALSOU": 3.7})
            self.assertEqual(decoded["depcnt"]["features"][0]["properties"], {"VALDCO": 5.0})
            self.assertEqual(
                decoded["depare"]["features"][0]["properties"],
                {"DRVAL1": 2.0, "DRVAL2": 5.0},
            )
            self.assertEqual(
                decoded["drgare"]["features"][0]["properties"],
                {"DRVAL1": 9.9, "OBJNAM": "Harbor Channel"},
            )
            self.assertEqual(decoded["sbdare"]["features"][0]["properties"], {"NATSUR": "1,4"})
            # Mixed Point + LineString + Polygon all preserved in sndwav!
            sndwav_types = {f["geometry"]["type"] for f in decoded["sndwav"]["features"]}
            self.assertEqual(sndwav_types, {"Point", "LineString", "Polygon"})

    def test_fast_mvt_encoder_matches_mapbox_vector_tile_spec_with_holes(self) -> None:
        import mapbox_vector_tile
        from shapely.geometry import LineString, Point, Polygon

        poly_with_hole = Polygon(
            [(10.0, 10.0), (90.0, 10.0), (90.0, 90.0), (10.0, 90.0), (10.0, 10.0)],
            [[(30.0, 30.0), (30.0, 70.0), (70.0, 70.0), (70.0, 30.0), (30.0, 30.0)]],
        )
        layers = [
            {
                "name": "nautical",
                "features": [
                    {"geometry": Point(25.0, 75.0), "properties": {"VALSOU": 3.5}},
                    {"geometry": LineString([(10.0, 20.0), (80.0, 60.0)]), "properties": {"VALDCO": 10.0}},
                    {"geometry": poly_with_hole, "properties": {"DRVAL1": -2.8, "OBJNAM": "Shoal"}},
                ],
            }
        ]
        fast_raw = _encode_mvt_tile_fast(layers, left=0.0, bottom=0.0, right=100.0, top=100.0)
        ref_raw = mapbox_vector_tile.encode(
            layers,
            default_options={"quantize_bounds": (0.0, 0.0, 100.0, 100.0), "extents": 4096, "y_coord_down": False},
        )
        dec_fast = mapbox_vector_tile.decode(fast_raw)
        dec_ref = mapbox_vector_tile.decode(ref_raw)
        self.assertEqual(len(dec_fast["nautical"]["features"]), 3)
        for f_fast, f_ref in zip(dec_fast["nautical"]["features"], dec_ref["nautical"]["features"]):
            self.assertEqual(f_fast["properties"], f_ref["properties"])
            self.assertEqual(f_fast["geometry"]["type"], f_ref["geometry"]["type"])
        # Verify exact Point quantization and interior hole ring preservation
        self.assertEqual(
            dec_fast["nautical"]["features"][0]["geometry"]["coordinates"],
            dec_ref["nautical"]["features"][0]["geometry"]["coordinates"],
        )
        self.assertEqual(len(dec_fast["nautical"]["features"][2]["geometry"]["coordinates"]), 2)

    def test_fast_mvt_encoder_roundtrips_multi_geometries(self) -> None:
        import mapbox_vector_tile
        from shapely.geometry import (
            LineString,
            MultiLineString,
            MultiPoint,
            MultiPolygon,
            Point,
            Polygon,
        )

        mp = MultiPoint([Point(15.0, 20.0), Point(45.0, 55.0), Point(80.0, 85.0)])
        mls = MultiLineString(
            [
                LineString([(10.0, 15.0), (40.0, 35.0), (45.0, 60.0)]),
                LineString([(60.0, 20.0), (90.0, 80.0)]),
            ]
        )
        poly_a_with_hole = Polygon(
            [(5.0, 5.0), (45.0, 5.0), (45.0, 45.0), (5.0, 45.0), (5.0, 5.0)],
            [[(15.0, 15.0), (15.0, 35.0), (35.0, 35.0), (35.0, 15.0), (15.0, 15.0)]],
        )
        poly_b = Polygon([(55.0, 55.0), (95.0, 55.0), (95.0, 95.0), (55.0, 95.0), (55.0, 55.0)])
        mpoly = MultiPolygon([poly_a_with_hole, poly_b])

        layers = [
            {
                "name": "multi",
                "features": [
                    {"geometry": mp, "properties": {"kind": "soundings"}},
                    {"geometry": mls, "properties": {"VALDCO": 5.0}},
                    {"geometry": mpoly, "properties": {"DRVAL1": 2.0, "DRVAL2": 5.0}},
                ],
            }
        ]
        fast_raw = _encode_mvt_tile_fast(layers, left=0.0, bottom=0.0, right=100.0, top=100.0)
        ref_raw = mapbox_vector_tile.encode(
            layers,
            default_options={"quantize_bounds": (0.0, 0.0, 100.0, 100.0), "extents": 4096, "y_coord_down": False},
        )
        dec_fast = mapbox_vector_tile.decode(fast_raw)
        dec_ref = mapbox_vector_tile.decode(ref_raw)

        feats_fast = dec_fast["multi"]["features"]
        feats_ref = dec_ref["multi"]["features"]
        self.assertEqual(len(feats_fast), 3)
        self.assertEqual([f["geometry"]["type"] for f in feats_fast], ["MultiPoint", "MultiLineString", "MultiPolygon"])
        self.assertEqual([f["properties"] for f in feats_fast], [f["properties"] for f in feats_ref])

        # Exact MultiPoint & MultiLineString coordinates match reference encoder.
        self.assertEqual(feats_fast[0]["geometry"]["coordinates"], feats_ref[0]["geometry"]["coordinates"])
        self.assertEqual(feats_fast[1]["geometry"]["coordinates"], feats_ref[1]["geometry"]["coordinates"])

        # MultiPolygon preserves both polygons and the interior hole ring on polygon 0.
        fast_mpoly_coords = feats_fast[2]["geometry"]["coordinates"]
        self.assertEqual(len(fast_mpoly_coords), 2)
        ring_counts = sorted(len(p) for p in fast_mpoly_coords)
        self.assertEqual(ring_counts, [1, 2])


if __name__ == "__main__":
    unittest.main()
