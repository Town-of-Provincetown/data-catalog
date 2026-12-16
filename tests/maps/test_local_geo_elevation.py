"""Unit and integration tests for #199 Elevation, Topobathymetry, and Harbor Depth."""

from __future__ import annotations

import copy
import json
import math
import struct
import tempfile
import unittest
import zlib
from pathlib import Path

import numpy as np
from pyproj import Transformer

from maps.builders.elevation import (
    INT16_NODATA,
    PNG_SIGNATURE,
    FeatheredTier,
    MultiResTopobathySampler,
    build_elevation,
    decode_geotiff_float32,
    decode_int16_grid,
    decode_png,
    decode_terrarium_rgb,
    encode_int16_grid,
    encode_png_rgb,
    encode_png_rgba,
    encode_terrarium_rgb,
    inspect_png,
    render_hillshade_rgba,
    sample_terrarium_pmtiles_point,
)
from maps.builders.elevation.builder import (
    RegularGrid,
    _build_catalog_offline_grids,
    _measure_rendered_transition_seams,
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

    def test_int16_codec_rejects_nonfinite_offset(self) -> None:
        arr = np.array([1.0, 2.0, 3.0], dtype=np.float64)
        raw = encode_int16_grid(arr, offset=0.0)
        for bad in (float("nan"), float("inf"), float("-inf")):
            with self.assertRaises(ValueError):
                encode_int16_grid(arr, offset=bad)
            with self.assertRaises(ValueError):
                decode_int16_grid(raw, offset=bad)

    def test_decode_geotiff_float32_tiled_sparse_and_stripped_deflate(self) -> None:
        def _build_tiff(entries: list[tuple[int, int, int, bytes]], extra: bytes) -> bytes:
            # Header (8) + IFD count (2) + entries (12*N) + next_ifd (4) + extra
            header_and_ifd_len = 8 + 2 + 12 * len(entries) + 4
            buf = bytearray(b"II" + struct.pack("<HI", 42, 8))
            buf.extend(struct.pack("<H", len(entries)))
            deferred = bytearray()
            for tag_id, ftype, count, payload in sorted(entries, key=lambda e: e[0]):
                if len(payload) <= 4:
                    padded = payload.ljust(4, b"\x00")
                    buf.extend(struct.pack("<HHI4s", tag_id, ftype, count, padded))
                else:
                    off = header_and_ifd_len + len(extra) + len(deferred)
                    buf.extend(struct.pack("<HHII", tag_id, ftype, count, off))
                    deferred.extend(payload)
            buf.extend(struct.pack("<I", 0))
            buf.extend(extra)
            buf.extend(deferred)
            return bytes(buf)

        # (a) 4x4 tiled uncompressed float32 TIFF with 2x2 tiles; tile (0, 1) sparse (offset=0, count=0)
        t00 = struct.pack("<4f", 1.5, 2.5, 3.5, 4.5)
        t10 = struct.pack("<4f", -10.0, -9999.0, 5.25, 6.25)
        t11 = struct.pack("<4f", 7.0, 8.0, -3.4028235e38, 9.0)
        # 10 entries -> IFD ends at 8 + 2 + 120 + 4 = 134
        base_off = 8 + 2 + 12 * 10 + 4
        tile_blob = t00 + t10 + t11
        off_t00 = base_off
        off_t10 = off_t00 + len(t00)
        off_t11 = off_t10 + len(t10)
        tiled_bytes = _build_tiff(
            [
                (256, 4, 1, struct.pack("<I", 4)),
                (257, 4, 1, struct.pack("<I", 4)),
                (258, 3, 1, struct.pack("<H", 32)),
                (259, 3, 1, struct.pack("<H", 1)),
                (277, 3, 1, struct.pack("<H", 1)),
                (322, 4, 1, struct.pack("<I", 2)),
                (323, 4, 1, struct.pack("<I", 2)),
                (324, 4, 4, struct.pack("<4I", off_t00, 0, off_t10, off_t11)),
                (325, 4, 4, struct.pack("<4I", len(t00), 0, len(t10), len(t11))),
                (339, 3, 1, struct.pack("<H", 3)),
            ],
            tile_blob,
        )
        arr_t, _ = decode_geotiff_float32(tiled_bytes)
        self.assertEqual(arr_t.shape, (4, 4))
        self.assertAlmostEqual(float(arr_t[0, 0]), 1.5, places=5)
        self.assertAlmostEqual(float(arr_t[1, 1]), 4.5, places=5)
        self.assertTrue(math.isnan(float(arr_t[0, 2])), "Sparse tile must decode strictly to NaN")
        self.assertTrue(math.isnan(float(arr_t[1, 3])), "Sparse tile must decode strictly to NaN")
        self.assertAlmostEqual(float(arr_t[2, 0]), -10.0, places=5)
        self.assertTrue(math.isnan(float(arr_t[3, 2])), "Extreme float32 sentinel must decode to NaN")
        self.assertAlmostEqual(float(arr_t[3, 3]), 9.0, places=5)

        # (b) 3x2 stripped DEFLATE float32 TIFF with GDAL_NODATA = "-9999.0"
        strip0 = zlib.compress(struct.pack("<3f", 12.25, -9999.0, 14.5))
        strip1 = zlib.compress(struct.pack("<3f", -5.5, 0.0, 27.75))
        # 10 entries -> IFD ends at 134
        s_base = 8 + 2 + 12 * 10 + 4
        strip_blob = strip0 + strip1
        stripped_bytes = _build_tiff(
            [
                (256, 4, 1, struct.pack("<I", 3)),
                (257, 4, 1, struct.pack("<I", 2)),
                (258, 3, 1, struct.pack("<H", 32)),
                (259, 3, 1, struct.pack("<H", 8)),
                (273, 4, 2, struct.pack("<2I", s_base, s_base + len(strip0))),
                (277, 3, 1, struct.pack("<H", 1)),
                (278, 4, 1, struct.pack("<I", 1)),
                (279, 4, 2, struct.pack("<2I", len(strip0), len(strip1))),
                (339, 3, 1, struct.pack("<H", 3)),
                (42113, 2, 8, b"-9999.0\x00"),
            ],
            strip_blob,
        )
        arr_s, tags_s = decode_geotiff_float32(stripped_bytes)
        self.assertEqual(arr_s.shape, (2, 3))
        self.assertEqual(tags_s[42113], "-9999.0")
        self.assertAlmostEqual(float(arr_s[0, 0]), 12.25, places=5)
        self.assertTrue(math.isnan(float(arr_s[0, 1])), "GDAL_NODATA must decode to NaN")
        self.assertAlmostEqual(float(arr_s[0, 2]), 14.5, places=5)
        self.assertAlmostEqual(float(arr_s[1, 0]), -5.5, places=5)
        self.assertAlmostEqual(float(arr_s[1, 1]), 0.0, places=5)
        self.assertAlmostEqual(float(arr_s[1, 2]), 27.75, places=5)

        # Negative validation checks: bad magic and unsupported compression
        with self.assertRaises(ValueError):
            decode_geotiff_float32(b"II" + struct.pack("<HI", 43, 8))
        bad_comp = _build_tiff(
            [
                (256, 4, 1, struct.pack("<I", 2)),
                (257, 4, 1, struct.pack("<I", 2)),
                (258, 3, 1, struct.pack("<H", 32)),
                (259, 3, 1, struct.pack("<H", 5)),  # LZW unsupported
                (339, 3, 1, struct.pack("<H", 3)),
            ],
            b"",
        )
        with self.assertRaises(ValueError):
            decode_geotiff_float32(bad_comp)

        # DEF-2: zero or negative TileWidth, TileLength, and RowsPerStrip must raise ValueError
        # (never ZeroDivisionError and never silently returning an all-NaN array)
        bad_tile_w = _build_tiff(
            [
                (256, 4, 1, struct.pack("<I", 4)),
                (257, 4, 1, struct.pack("<I", 4)),
                (258, 3, 1, struct.pack("<H", 32)),
                (259, 3, 1, struct.pack("<H", 1)),
                (277, 3, 1, struct.pack("<H", 1)),
                (322, 4, 1, struct.pack("<I", 0)),
                (323, 4, 1, struct.pack("<I", 2)),
                (324, 4, 1, struct.pack("<I", 0)),
                (325, 4, 1, struct.pack("<I", 0)),
                (339, 3, 1, struct.pack("<H", 3)),
            ],
            b"",
        )
        with self.assertRaises(ValueError):
            decode_geotiff_float32(bad_tile_w)

        bad_tile_h = _build_tiff(
            [
                (256, 4, 1, struct.pack("<I", 4)),
                (257, 4, 1, struct.pack("<I", 4)),
                (258, 3, 1, struct.pack("<H", 32)),
                (259, 3, 1, struct.pack("<H", 1)),
                (277, 3, 1, struct.pack("<H", 1)),
                (322, 4, 1, struct.pack("<I", 2)),
                (323, 4, 1, struct.pack("<I", 0)),
                (324, 4, 1, struct.pack("<I", 0)),
                (325, 4, 1, struct.pack("<I", 0)),
                (339, 3, 1, struct.pack("<H", 3)),
            ],
            b"",
        )
        with self.assertRaises(ValueError):
            decode_geotiff_float32(bad_tile_h)

        bad_rps_zero = _build_tiff(
            [
                (256, 4, 1, struct.pack("<I", 4)),
                (257, 4, 1, struct.pack("<I", 4)),
                (258, 3, 1, struct.pack("<H", 32)),
                (259, 3, 1, struct.pack("<H", 1)),
                (273, 4, 1, struct.pack("<I", 0)),
                (277, 3, 1, struct.pack("<H", 1)),
                (278, 4, 1, struct.pack("<I", 0)),
                (279, 4, 1, struct.pack("<I", 0)),
                (339, 3, 1, struct.pack("<H", 3)),
            ],
            b"",
        )
        with self.assertRaises(ValueError):
            decode_geotiff_float32(bad_rps_zero)

        bad_rps_neg = _build_tiff(
            [
                (256, 4, 1, struct.pack("<I", 4)),
                (257, 4, 1, struct.pack("<I", 4)),
                (258, 3, 1, struct.pack("<H", 32)),
                (259, 3, 1, struct.pack("<H", 1)),
                (273, 4, 1, struct.pack("<I", 0)),
                (277, 3, 1, struct.pack("<H", 1)),
                (278, 9, 1, struct.pack("<i", -1)),  # SLONG -1
                (279, 4, 1, struct.pack("<I", 0)),
                (339, 3, 1, struct.pack("<H", 3)),
            ],
            b"",
        )
        with self.assertRaises(ValueError):
            decode_geotiff_float32(bad_rps_neg)

    def test_encode_int16_grid_clamps_extreme_finite_values_without_int64_overflow(self) -> None:
        # DEF-5: finite values exceeding int64 range must clamp to +32767/-32767 without sign inversion
        src = np.array([1e20, -1e20, -655.36, 655.36, np.nan, np.inf, -np.inf], dtype=np.float64)
        raw = encode_int16_grid(src)
        self.assertEqual(
            list(struct.unpack("<7h", raw)),
            [32767, -32767, -32767, 32767, -32768, -32768, -32768],
        )
        dec = decode_int16_grid(raw)
        self.assertAlmostEqual(float(dec[0]), 655.34, places=2)
        self.assertAlmostEqual(float(dec[1]), -655.34, places=2)
        self.assertAlmostEqual(float(dec[2]), -655.34, places=2)
        self.assertAlmostEqual(float(dec[3]), 655.34, places=2)
        self.assertTrue(all(math.isnan(float(v)) for v in dec[4:]))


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
        self.assertIs(qa["all_control_points_within_tolerance"], True)
        for cp in qa["control_points"]:
            self.assertEqual(cp["sample_source"], "terrarium_pmtiles_z14_pixel")
            self.assertIs(cp["within_1_5ft_tolerance"], True)
            self.assertLessEqual(abs(cp["sampled_ft"] - cp["expected_ft"]), 1.5)
        hb = qa["harbor_seabed"]
        self.assertGreaterEqual(hb["min_navd88_ft"], -160.0)
        self.assertLess(hb["min_navd88_ft"], 0.0)
        self.assertGreater(hb["max_navd88_ft"], 0.0)
        self.assertLessEqual(hb["max_navd88_ft"], 100.0)
        self.assertLessEqual(qa["max_seam_step_ft"], 5.0)
        rt = qa["seam_continuity"]["details"]["rendered_transitions"]
        self.assertLessEqual(rt["max_step_ft"], 5.0)
        self.assertEqual(rt["total_points_over_5ft"], 0)
        self.assertGreaterEqual(qa["max_seam_step_ft"], rt["max_step_ft"])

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

    def test_z14_terrarium_pmtiles_decode_parity_with_qa_report(self) -> None:
        with tempfile.TemporaryDirectory(prefix="test_199_z14_parity_") as tmp:
            res = build_elevation(
                catalog_root=ROOT,
                out_dir=Path(tmp),
                mode="offline",
                source_dir=Path(tmp) / "nonexistent_force_catalog_offline",
                minzoom=10,
                maxzoom=14,
            )
            pmtiles_bytes = Path(res["terrarium_pmtiles_path"]).read_bytes()
            qa = json.loads((Path(tmp) / "qa_report.json").read_text(encoding="utf-8"))
            for cp in qa["control_points"]:
                lon, lat = cp["lonlat"]
                decoded_nearest, decoded_bilinear = sample_terrarium_pmtiles_point(
                    pmtiles_bytes, float(lon), float(lat), zoom=14
                )
                self.assertIsNotNone(decoded_nearest)
                assert decoded_nearest is not None
                self.assertEqual(cp["sample_source"], "terrarium_pmtiles_z14_pixel")
                self.assertEqual(cp["sampled_ft"], round(decoded_nearest, 2))
                if decoded_bilinear is not None:
                    self.assertEqual(cp["terrarium_bilinear_ft"], round(decoded_bilinear, 2))

    def test_corrupted_shifted_dem_cannot_pass_qa_tolerance(self) -> None:
        # Adversarial anti-cheating gate: feeding a flat +500.0 ft DEM MUST fail QA tolerance honestly!
        with tempfile.TemporaryDirectory(prefix="test_199_corrupt_") as tmp:
            fake_mac = Path(tmp) / "fake_mac"
            (fake_mac / "marine").mkdir(parents=True)
            (fake_mac / "terrain" / "lod0").mkdir(parents=True)
            (fake_mac / "marine" / "harbor_bathy.bin").write_bytes(
                encode_int16_grid(np.full((256, 256), 500.0, dtype=np.float64))
            )
            (fake_mac / "terrain" / "lod0" / "lod0_r0_c0.bin").write_bytes(
                encode_int16_grid(np.full((257, 257), 500.0, dtype=np.float64))
            )
            out_dir = Path(tmp) / "out"
            build_elevation(
                catalog_root=ROOT,
                out_dir=out_dir,
                mode="offline",
                source_dir=fake_mac,
                minzoom=10,
                maxzoom=12,
            )
            qa = json.loads((out_dir / "qa_report.json").read_text(encoding="utf-8"))
            self.assertIs(qa["all_control_points_within_tolerance"], False)
            self.assertIsNotNone(qa["max_control_point_delta_ft"])
            self.assertGreater(qa["max_control_point_delta_ft"], 10.0)
            for cp in qa["control_points"]:
                self.assertIs(cp["within_1_5ft_tolerance"], False)
                self.assertGreater(abs(cp["delta_ft"]), 10.0)
                self.assertEqual(cp["sample_source"], "terrarium_pmtiles_z12_pixel")

    def test_feathered_lod_transitions_eliminate_cliff_seams_and_detector_catches_unfeathered(self) -> None:
        lod0_grid = RegularGrid(
            name="lod0_flat",
            data=np.zeros((17, 17), dtype=np.float64),
            x_min=-32000.0,
            x_max=32000.0,
            z_min=-32000.0,
            z_max=32000.0,
            dx=4000.0,
            dz=4000.0,
            cell_centered=False,
        )
        lod2_grid = RegularGrid(
            name="lod2_step",
            data=np.full((49, 81), 12.0, dtype=np.float64),
            x_min=-8000.0,
            x_max=12000.0,
            z_min=-6000.0,
            z_max=6000.0,
            dx=250.0,
            dz=250.0,
            cell_centered=False,
        )
        feathered = MultiResTopobathySampler(
            [
                FeatheredTier("lod0", [lod0_grid], -32000.0, 32000.0, -32000.0, 32000.0, feather_ft=0.0),
                FeatheredTier("lod2", [lod2_grid], -8000.0, 12000.0, -6000.0, 6000.0, feather_ft=500.0),
            ],
            source_mode="synthetic_feathered",
        )
        unfeathered = MultiResTopobathySampler(
            [
                FeatheredTier("lod0", [lod0_grid], -32000.0, 32000.0, -32000.0, 32000.0, feather_ft=0.0),
                FeatheredTier("lod2", [lod2_grid], -8000.0, 12000.0, -6000.0, 6000.0, feather_ft=0.0),
            ],
            source_mode="synthetic_unfeathered",
        )
        f_seams = _measure_rendered_transition_seams(feathered)
        self.assertLessEqual(f_seams["max_step_ft"], 1.0)
        self.assertEqual(f_seams["total_points_over_5ft"], 0)

        u_seams = _measure_rendered_transition_seams(unfeathered)
        self.assertGreaterEqual(u_seams["max_step_ft"], 11.9)
        self.assertGreater(u_seams["total_points_over_5ft"], 0)

    def test_catalog_offline_grids_have_no_arbitrary_border_pinning(self) -> None:
        tr_4326_to_2249 = Transformer.from_crs("EPSG:4326", "EPSG:2249", always_xy=True)
        _, harbor_grid, _, _ = _build_catalog_offline_grids(ROOT, tr_4326_to_2249)
        hd = harbor_grid.data
        # Arbitrary border cells previously pinned to -155.22 and +96.40 must NOT be artificially pinned
        self.assertGreater(float(hd[-1, 0]), -150.0)
        self.assertLess(float(hd[0, 128]), 90.0)
        self.assertGreaterEqual(float(np.nanmin(hd)), -160.0)
        self.assertLess(float(np.nanmin(hd)), 0.0)
        self.assertGreater(float(np.nanmax(hd)), 0.0)
        self.assertLessEqual(float(np.nanmax(hd)), 100.0)

    def test_partial_and_full_nodata_harbor_bathy_serializes_without_nan_json_crash(self) -> None:
        # DEF-1: partial-nodata harbor_bathy.bin masking buoy_g3 (and all-nodata harbor_bathy.bin)
        # must serialize cleanly via json.dumps(..., allow_nan=False) with elev_navd88_ft: None.
        with tempfile.TemporaryDirectory(prefix="test_199_hb_nodata_") as tmp:
            fake_mac = Path(tmp) / "fake_mac"
            (fake_mac / "marine").mkdir(parents=True)
            (fake_mac / "terrain" / "lod0").mkdir(parents=True)
            (fake_mac / "terrain" / "lod0" / "lod0_r0_c0.bin").write_bytes(
                encode_int16_grid(np.full((257, 257), -10.0, dtype=np.float64))
            )

            # (a) Partial nodata covering buoy_g3 slice [80:160, 140:220]
            hb_partial = np.full((256, 256), -18.5, dtype=np.float64)
            hb_partial[80:160, 140:220] = np.nan
            (fake_mac / "marine" / "harbor_bathy.bin").write_bytes(encode_int16_grid(hb_partial))

            out_partial = Path(tmp) / "out_partial"
            build_elevation(
                catalog_root=ROOT,
                out_dir=out_partial,
                mode="offline",
                source_dir=fake_mac,
                minzoom=12,
                maxzoom=12,
            )
            qa_partial = json.loads((out_partial / "qa_report.json").read_text(encoding="utf-8"))
            by_id = {st["id"]: st for st in qa_partial["harbor_seabed"]["seabed_samples"]}
            self.assertIsNone(by_id["buoy_g3"]["elev_navd88_ft"])
            self.assertEqual(qa_partial["harbor_seabed"]["nodata_count"], 80 * 80)
            self.assertAlmostEqual(qa_partial["harbor_seabed"]["min_navd88_ft"], -18.5, places=2)
            self.assertAlmostEqual(qa_partial["harbor_seabed"]["max_navd88_ft"], -18.5, places=2)

            # (b) All-nodata harbor_bathy.bin must guard empty hb_valid cleanly
            hb_all_nd = np.full((256, 256), np.nan, dtype=np.float64)
            (fake_mac / "marine" / "harbor_bathy.bin").write_bytes(encode_int16_grid(hb_all_nd))

            out_all = Path(tmp) / "out_all"
            res_all = build_elevation(
                catalog_root=ROOT,
                out_dir=out_all,
                mode="offline",
                source_dir=fake_mac,
                minzoom=12,
                maxzoom=12,
            )
            qa_all = json.loads((out_all / "qa_report.json").read_text(encoding="utf-8"))
            self.assertEqual(qa_all["harbor_seabed"]["nodata_count"], 256 * 256)
            self.assertIsNone(qa_all["harbor_seabed"]["min_navd88_ft"])
            self.assertIsNone(qa_all["harbor_seabed"]["max_navd88_ft"])
            self.assertEqual(res_all["harbor_range_navd88_ft"], [None, None])
            for st in qa_all["harbor_seabed"]["seabed_samples"]:
                self.assertIsNone(st["elev_navd88_ft"])


if __name__ == "__main__":
    unittest.main()
