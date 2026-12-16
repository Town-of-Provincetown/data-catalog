"""Unit and integration tests for #199 Elevation, Topobathymetry, and Harbor Depth."""

from __future__ import annotations

import copy
import json
import math
import struct
import tempfile
import unittest
from pathlib import Path

import numpy as np

from maps.builders.elevation import (
    INT16_NODATA,
    PNG_SIGNATURE,
    build_elevation,
    decode_int16_grid,
    decode_png,
    decode_terrarium_rgb,
    encode_int16_grid,
    encode_png_rgb,
    encode_png_rgba,
    encode_terrarium_rgb,
    inspect_png,
    render_hillshade_rgba,
)
from maps.server.pmtiles import Compression, PMTilesHeader, TileType, decode_directory
from maps.validate import validate_manifest, validate_manifest_file

ROOT = Path(__file__).resolve().parents[2]
ELEVATION_DIR = ROOT / "maps" / "builders" / "elevation"


class RasterCodecsAndInt16NodataTests(unittest.TestCase):
    """Test Int16 nodata masking, Terrarium RGB round-trip, PNG codec, and Horn hillshade."""

    def test_decode_int16_grid_masks_nodata_before_scaling_on_full_393216_buffer(self) -> None:
        # 512 x 384 = 196,608 Int16 cells = 393,216 bytes
        vals = [-32768, 250, -1000, 0, 4498] + [100] * (512 * 384 - 5)
        raw = struct.pack("<196608h", *vals)
        self.assertEqual(len(raw), 393216)

        arr_1d = decode_int16_grid(raw)
        self.assertEqual(arr_1d.shape, (196608,))
        self.assertTrue(math.isnan(float(arr_1d[0])), "-32768 must decode strictly to NaN, never -655.36 or 0.0")
        self.assertAlmostEqual(float(arr_1d[1]), 5.0, places=6)
        self.assertAlmostEqual(float(arr_1d[2]), -20.0, places=6)
        self.assertAlmostEqual(float(arr_1d[3]), 0.0, places=6)
        self.assertAlmostEqual(float(arr_1d[4]), 89.96, places=6)
        self.assertFalse(np.any(np.isclose(arr_1d[np.isfinite(arr_1d)], -655.36, atol=0.05)))

        # Verify Path input + 2D reshape
        with tempfile.TemporaryDirectory(prefix="test_199_i16_") as tmp:
            p = Path(tmp) / "grid.bin"
            p.write_bytes(raw)
            arr_2d = decode_int16_grid(p, width=512, height=384)
            self.assertEqual(arr_2d.shape, (384, 512))
            self.assertTrue(math.isnan(float(arr_2d[0, 0])))
            self.assertAlmostEqual(float(arr_2d[0, 1]), 5.0, places=6)

        # Verify encode_int16_grid round-trip and clamping away from -32768
        src = np.array([[np.nan, 5.0, -20.46], [-155.22, 96.40, -9999.0]], dtype=np.float64)
        enc = encode_int16_grid(src)
        dec = decode_int16_grid(enc, width=3, height=2)
        self.assertTrue(math.isnan(float(dec[0, 0])))
        self.assertAlmostEqual(float(dec[0, 1]), 5.0, places=4)
        self.assertAlmostEqual(float(dec[0, 2]), -20.46, places=4)
        self.assertAlmostEqual(float(dec[1, 0]), -155.22, places=4)
        self.assertAlmostEqual(float(dec[1, 1]), 96.40, places=4)
        # Extreme finite value clamps to -32767 * 0.02 = -655.34, never colliding with -32768 nodata
        self.assertTrue(math.isfinite(float(dec[1, 2])))
        self.assertAlmostEqual(float(dec[1, 2]), -655.34, places=2)

        with self.assertRaises(ValueError):
            decode_int16_grid(b"\x00\x01\x02")

    def test_terrarium_rgb_round_trip_and_nodata_sentinel(self) -> None:
        elev_m = np.array(
            [
                [np.nan, -50.0, -10.29],
                [0.0, 2.6386, 27.4502],
            ],
            dtype=np.float64,
        )
        rgb = encode_terrarium_rgb(elev_m)
        self.assertEqual(rgb.shape, (2, 3, 3))
        self.assertEqual(tuple(int(c) for c in rgb[0, 0]), (0, 0, 0))

        dec_nan = decode_terrarium_rgb(rgb, nodata_to_nan=True)
        self.assertTrue(math.isnan(float(dec_nan[0, 0])))
        for r, c in ((0, 1), (0, 2), (1, 0), (1, 1), (1, 2)):
            self.assertAlmostEqual(float(dec_nan[r, c]), float(elev_m[r, c]), delta=0.005)

        dec_raw = decode_terrarium_rgb(rgb, nodata_to_nan=False)
        self.assertAlmostEqual(float(dec_raw[0, 0]), -32768.0, places=4)

        # PNG RGB round-trip preserves exact Terrarium bytes
        png_bytes = encode_png_rgb(rgb)
        self.assertTrue(png_bytes.startswith(PNG_SIGNATURE))
        info = inspect_png(png_bytes)
        self.assertEqual((info["width"], info["height"], info["color_type"]), (3, 2, 2))
        decoded_rgb = decode_png(png_bytes)
        self.assertTrue(np.array_equal(rgb, decoded_rgb))

    def test_hillshade_rgba_and_png_round_trip(self) -> None:
        xs = np.linspace(-500.0, 500.0, 32)
        ys = np.linspace(-500.0, 500.0, 32)
        gx, gy = np.meshgrid(xs, ys)
        elev_ft = 40.0 * np.exp(-((gx**2 + gy**2) / (250.0**2))) - 15.0
        elev_ft[0, :4] = np.nan

        rgba = render_hillshade_rgba(elev_ft, cell_size_ft=31.25)
        self.assertEqual(rgba.shape, (32, 32, 4))
        self.assertTrue(np.all(rgba[0, :4, 3] == 0), "Nodata pixels must have alpha == 0")
        self.assertTrue(np.all(rgba[1:, :, 3] == 255), "Valid pixels must have alpha == 255")
        self.assertGreater(float(np.std(rgba[1:, :, :3])), 5.0, "Hillshade must have non-blank relief contrast")

        png_bytes = encode_png_rgba(rgba)
        info = inspect_png(png_bytes)
        self.assertEqual((info["width"], info["height"], info["color_type"]), (32, 32, 6))
        self.assertTrue(np.array_equal(rgba, decode_png(png_bytes)))


class ElevationBuilderAndCheckedInArtifactsTests(unittest.TestCase):
    """Test deterministic offline build, PMTiles v3 readback, QA reports, and #191 validator gates."""

    def test_offline_builder_determinism_and_pmtiles_v3_readback(self) -> None:
        with tempfile.TemporaryDirectory(prefix="test_199_a_") as tmp_a, tempfile.TemporaryDirectory(
            prefix="test_199_b_"
        ) as tmp_b:
            res_a = build_elevation(
                catalog_root=ROOT,
                out_dir=Path(tmp_a),
                mode="offline",
                source_dir=Path(tmp_a) / "nonexistent_force_catalog_offline",
                minzoom=10,
                maxzoom=11,
            )
            res_b = build_elevation(
                catalog_root=ROOT,
                out_dir=Path(tmp_b),
                mode="offline",
                source_dir=Path(tmp_b) / "nonexistent_force_catalog_offline",
                minzoom=10,
                maxzoom=11,
            )

            self.assertEqual(res_a["terrarium_pmtiles_sha256"], res_b["terrarium_pmtiles_sha256"])
            self.assertEqual(res_a["hillshade_pmtiles_sha256"], res_b["hillshade_pmtiles_sha256"])
            self.assertEqual(res_a["harbor_bathy_bin_sha256"], res_b["harbor_bathy_bin_sha256"])
            self.assertEqual(res_a["harbor_bathy_bin_bytes"], 256 * 256 * 2)
            self.assertEqual(validate_manifest_file(Path(res_a["manifest_path"]), catalog_root=ROOT), [])

            # Read back Terrarium and Hillshade PMTiles v3 headers & tiles
            for key, expected_channels in (("terrarium_pmtiles_path", 3), ("hillshade_pmtiles_path", 4)):
                raw = Path(res_a[key]).read_bytes()
                hdr = PMTilesHeader.unpack(raw)
                self.assertEqual(hdr.tile_type, TileType.PNG)
                self.assertEqual(hdr.tile_compression, Compression.NONE)
                self.assertEqual(hdr.internal_compression, Compression.GZIP)
                self.assertGreaterEqual(hdr.addressed_tiles_count, 1)

                entries = decode_directory(
                    raw[hdr.root_dir_offset : hdr.root_dir_offset + hdr.root_dir_length],
                    compression=hdr.internal_compression,
                )
                first = entries[0]
                tile_bytes = raw[
                    hdr.tile_data_offset + first.offset : hdr.tile_data_offset + first.offset + first.length
                ]
                self.assertTrue(tile_bytes.startswith(PNG_SIGNATURE))
                img = decode_png(tile_bytes)
                self.assertEqual(img.shape, (256, 256, expected_channels))

    def test_checked_in_artifacts_manifest_qa_coverage_and_negative_gates(self) -> None:
        manifest_path = ELEVATION_DIR / "manifest.json"
        qa_path = ELEVATION_DIR / "qa_report.json"
        cov_path = ELEVATION_DIR / "coverage.json"
        preview_path = ELEVATION_DIR / "relief_preview.png"

        # Zero .pmtiles or .bin files checked into Git
        self.assertEqual(list(ELEVATION_DIR.rglob("*.pmtiles")), [])
        self.assertEqual(list(ELEVATION_DIR.rglob("*.bin")), [])

        # Validate manifest via #191 validator
        self.assertEqual(validate_manifest_file(manifest_path, catalog_root=ROOT), [])
        manifest_doc = json.loads(manifest_path.read_text(encoding="utf-8"))
        for asset in manifest_doc["assets"]:
            self.assertEqual(asset["vertical_datum"]["datum"], "NAVD88")
            self.assertNotIn(asset["nodata"], (None, 0, 0.0))
            self.assertIn("Not for navigation.", asset["rights"]["display_warning"])
            if asset["kind"] == "numeric_grid":
                self.assertEqual(asset["grid"]["units"], "ftUS")

        # Negative test 1: stripping vertical_datum must be rejected by maps.validate
        no_vd = copy.deepcopy(manifest_doc)
        no_vd["assets"][0].pop("vertical_datum", None)
        self.assertTrue(len(validate_manifest(no_vd, catalog_root=ROOT)) > 0)

        # Negative test 2: citing any restricted CCS original must be rejected by maps.validate
        restricted_ids = (
            "terrain." + "bathymetry-survey",
            "terrain." + "bathymetry-edited",
            "survey." + "harbor-delivery",
            "survey." + "sidescan",
            "survey." + "targets",
        )
        for bad_id in restricted_ids:
            mutated = copy.deepcopy(manifest_doc)
            mutated["assets"][0]["parents"].append({"id": bad_id, "edition": "2026-12-14.1"})
            self.assertTrue(
                len(validate_manifest(mutated, catalog_root=ROOT)) > 0,
                f"Expected restricted CCS parent {bad_id!r} to be rejected",
            )

        # Raw substring scan over elevation JSON files: zero restricted CCS original IDs
        for jf in sorted(ELEVATION_DIR.rglob("*.json")):
            text = jf.read_text(encoding="utf-8")
            for bad_id in restricted_ids:
                self.assertNotIn(bad_id, text, f"Forbidden restricted ID {bad_id!r} in {jf.name}")

        # Verify QA report control points, harbor seabed range, and seam continuity
        qa = json.loads(qa_path.read_text(encoding="utf-8"))
        cp_ids = {cp["id"] for cp in qa["control_points"]}
        self.assertEqual(cp_ids, {"town_hall", "long_point_light", "kpvc_airport", "pilgrim_monument"})
        for cp in qa["control_points"]:
            self.assertLessEqual(abs(cp["sampled_ft"] - cp["expected_ft"]), 1.5)
        hb = qa["harbor_seabed"]
        self.assertGreaterEqual(hb["min_navd88_ft"], -160.0)
        self.assertLess(hb["min_navd88_ft"], 0.0)
        self.assertGreater(hb["max_navd88_ft"], 0.0)
        self.assertLessEqual(hb["max_navd88_ft"], 100.0)
        self.assertLessEqual(qa["max_seam_step_ft"], 5.0)

        # Verify relief_preview.png is valid non-blank PNG <= 30 KiB
        preview_bytes = preview_path.read_bytes()
        self.assertGreater(len(preview_bytes), 64)
        self.assertLessEqual(len(preview_bytes), 30 * 1024)
        info = inspect_png(preview_bytes)
        self.assertGreaterEqual(info["width"], 128)
        img = decode_png(preview_bytes)
        self.assertGreater(float(np.std(img[..., :3])), 10.0)

        # Verify coverage.json documents 3DEP, CUDEM, cleared CCS, and quarantines legacy 4.95 ft offset
        cov_text = cov_path.read_text(encoding="utf-8").lower()
        for tok in ("3dep", "cudem", "ccs", "5.462", "5.134", "4.95", "quarantine"):
            self.assertIn(tok, cov_text)

        # Verify every elevation file mentioning 4.95 includes an explicit quarantine flag
        for path in list(ELEVATION_DIR.rglob("*")) + [ROOT / "docs" / "maps" / "local-geography.md"]:
            if path.is_file() and path.suffix.lower() in (".json", ".md", ".py"):
                txt = path.read_text(encoding="utf-8")
                if "4.95" in txt:
                    low = txt.lower()
                    self.assertTrue(
                        any(flag in low for flag in ("unverified", "legacy", "quarantine", "limitation")),
                        f"4.95 appeared unflagged in {path.name}",
                    )


if __name__ == "__main__":
    unittest.main()
