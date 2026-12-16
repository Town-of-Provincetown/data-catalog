"""Unit and integration tests for #193 lightweight global vector basemap builder and shared PMTiles utilities.

Pure-stdlib + ``scripts/catalog/requirements.txt`` compatible at import time so every
manifest, protobuf filter, verifier, and HTTP 206 telemetry test runs in CI's catalog venv,
while live MVT/PMTiles encoding tests additionally run when builder wheels are installed.
"""

from __future__ import annotations

import dataclasses
import gzip
import importlib.util
import json
import math
import re
import tempfile
import unittest
import zlib
from pathlib import Path

from maps.builders.global_basemap import (
    ASSET_ID,
    GLOBAL_BOUNDS,
    GLOBAL_MAXZOOM,
    GLOBAL_MINZOOM,
    REQUIRED_LAYERS,
    WEB_MERCATOR_MAX_LAT,
    bbox_to_tile_ranges,
    build_global_manifest,
    filter_mvt_layers,
    inspect_mvt_layer_names,
    load_sources,
    lonlat_to_3857,
    lonlat_to_zxy,
    measure_range_pan_telemetry,
    read_pmtiles_tile,
    sha256_file,
    verify_pmtiles,
)
from maps.builders.global_basemap._tiles import (
    encode_mvt_tile,
    iter_mvt_layers,
    project_geojson_geometry_3857,
    tile_bounds_3857,
    write_pmtiles_v3_file,
)
from maps.builders.global_basemap.build import MANIFEST_PATH, SOURCES_PATH, TELEMETRY_PATH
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
_HAS_BUILD_DEPS = all(
    importlib.util.find_spec(mod) is not None
    for mod in ("shapely", "mapbox_vector_tile", "pmtiles")
)


def _encode_pb_bytes_field(field_num: int, payload: bytes) -> bytes:
    tag = (field_num << 3) | 2
    return encode_varint(tag) + encode_varint(len(payload)) + payload


def _encode_pb_varint_field(field_num: int, value: int) -> bytes:
    tag = (field_num << 3) | 0
    return encode_varint(tag) + encode_varint(value)


def _make_mvt_layer_wire(name: str, *, extra_payload: bytes = b"") -> bytes:
    """Construct a minimal valid MVT v2 Layer protobuf message."""
    body = (
        _encode_pb_varint_field(15, 2)  # version = 2
        + _encode_pb_bytes_field(1, name.encode("utf-8"))  # name
        + _encode_pb_varint_field(5, 4096)  # extent = 4096
        + extra_payload
    )
    return _encode_pb_bytes_field(3, body)  # Tile.layers (field 3)


def _make_mvt_tile_wire(layer_names: list[str], *, pad_bytes: int = 0, seed: str = "") -> bytes:
    import hashlib

    parts = []
    for idx, name in enumerate(layer_names):
        if pad_bytes:
            chunks = []
            counter = 0
            while sum(len(c) for c in chunks) < pad_bytes:
                chunks.append(
                    hashlib.sha256(f"{seed}:{name}:{idx}:{counter}".encode("utf-8")).hexdigest().encode("ascii")
                )
                counter += 1
            extra = _encode_pb_bytes_field(3, b"".join(chunks)[:pad_bytes])
        else:
            extra = b""
        parts.append(_make_mvt_layer_wire(name, extra_payload=extra))
    return b"".join(parts)


class NamespaceAndImportHygieneTests(unittest.TestCase):
    """Verify PEP 420 namespace-package invariants and zero forbidden __init__.py files."""

    def test_namespace_package_invariants_preserved(self) -> None:
        self.assertFalse(
            (REPO_ROOT / "maps" / "builders" / "__init__.py").exists(),
            "maps/builders/__init__.py MUST NOT exist (PEP 420 namespace package)",
        )
        self.assertFalse(
            (REPO_ROOT / "tests" / "maps" / "__init__.py").exists(),
            "tests/maps/__init__.py MUST NOT exist (shadows top-level maps package)",
        )


class WebMercatorCoordinateTests(unittest.TestCase):
    """Verify coordinate projection, antimeridian/polar clamping, and tile ranges."""

    def test_polar_and_antimeridian_clamping_stays_finite(self) -> None:
        for lon, lat in ((-180.0, 90.0), (180.0, -90.0), (-185.0, 89.5), (185.0, -89.5)):
            x, y = lonlat_to_3857(lon, lat)
            self.assertTrue(math.isfinite(x) and math.isfinite(y))
            z, tx, ty = lonlat_to_zxy(lon, lat, 4)
            self.assertEqual(z, 4)
            self.assertTrue(0 <= tx < 16 and 0 <= ty < 16)

    def test_provincetown_z14_tile_coordinates(self) -> None:
        z, x, y = lonlat_to_zxy(-70.184311611, 42.050976855, 14)
        self.assertEqual((z, x, y), (14, 4997, 6078))

    def test_bbox_to_tile_ranges_global_and_ne(self) -> None:
        self.assertEqual(bbox_to_tile_ranges(-180.0, -WEB_MERCATOR_MAX_LAT, 180.0, WEB_MERCATOR_MAX_LAT, 3), (0, 7, 0, 7))
        ne_z0 = bbox_to_tile_ranges(-74.0, 40.5, -66.5, 47.6, 0)
        self.assertEqual(ne_z0, (0, 0, 0, 0))
        left, bottom, right, top = tile_bounds_3857(0, 0, 0)
        self.assertLess(left, right)
        self.assertLess(bottom, top)


class LosslessMvtLayerFilterTests(unittest.TestCase):
    """Verify pure-stdlib top-level MVT v2 protobuf layer scanning and lossless filtering."""

    def test_filter_preserves_kept_layers_bit_for_bit(self) -> None:
        earth = _make_mvt_layer_wire("earth", extra_payload=_encode_pb_bytes_field(3, b"kind"))
        water = _make_mvt_layer_wire("water", extra_payload=_encode_pb_bytes_field(3, b"ocean"))
        buildings = _make_mvt_layer_wire("buildings", extra_payload=_encode_pb_bytes_field(3, b"height"))
        pois = _make_mvt_layer_wire("pois", extra_payload=_encode_pb_bytes_field(3, b"amenity"))
        roads = _make_mvt_layer_wire("roads", extra_payload=_encode_pb_bytes_field(3, b"highway"))
        raw = earth + water + buildings + pois + roads

        self.assertEqual(
            inspect_mvt_layer_names(raw),
            ["earth", "water", "buildings", "pois", "roads"],
        )
        filtered = filter_mvt_layers(raw, {"earth", "water", "roads"})
        self.assertEqual(filtered, earth + water + roads)
        self.assertEqual(inspect_mvt_layer_names(filtered), ["earth", "water", "roads"])

        # Empty intersection returns empty bytes cleanly.
        self.assertEqual(filter_mvt_layers(raw, {"nonexistent"}), b"")
        self.assertEqual(inspect_mvt_layer_names(b""), [])

    def test_corrupt_truncated_protobuf_raises_value_error(self) -> None:
        valid = _make_mvt_tile_wire(["land", "ocean"], pad_bytes=32)
        with self.assertRaises(ValueError):
            iter_mvt_layers(valid[:-5])
        with self.assertRaises(ValueError):
            inspect_mvt_layer_names(b"\x00")


class PMTilesVerifierAndTelemetryTests(unittest.TestCase):
    """Verify verify_pmtiles positive/negative controls and HTTP 206 pan telemetry."""

    def _build_fixture_archive(self, dest: Path) -> tuple[bytes, dict[str, object]]:
        tiles = {}
        for z in range(0, 4):
            n = 1 << z
            for x in range(n):
                for y in range(n):
                    tiles[(z, x, y)] = _make_mvt_tile_wire(
                        ["land", "ocean", "boundaries", "places"],
                        pad_bytes=512,
                        seed=f"{z}/{x}/{y}",
                    )
        meta = {
            "name": "Fixture Global",
            "vector_layers": [
                {"id": layer, "minzoom": 0, "maxzoom": 3, "fields": {}}
                for layer in REQUIRED_LAYERS
            ],
        }
        raw = build_pmtiles_v3(
            tiles,
            metadata=meta,
            bounds=GLOBAL_BOUNDS,
            center=(-45.0, 42.0, 2),
            tile_type=TileType.MVT,
            internal_compression=Compression.GZIP,
            tile_compression=Compression.GZIP,
        )
        dest.write_bytes(raw)
        return raw, meta

    def test_verify_pmtiles_accepts_valid_and_rejects_truncated_or_bitflipped(self) -> None:
        with tempfile.TemporaryDirectory(prefix="test_m3_verify_") as tmp:
            troot = Path(tmp)
            valid_pm = troot / "global-basemap.pmtiles"
            raw, _ = self._build_fixture_archive(valid_pm)
            sha = sha256_file(valid_pm)

            res = verify_pmtiles(
                valid_pm,
                expected_sha256=sha,
                expected_minzoom=0,
                expected_maxzoom=3,
                required_layers=REQUIRED_LAYERS,
                expected_bounds=GLOBAL_BOUNDS,
            )
            self.assertTrue(res["ok"], f"Valid archive rejected: {res}")
            self.assertEqual(res["sha256"], sha)
            self.assertEqual(res["size_bytes"], len(raw))
            self.assertEqual(set(res["vector_layers"]), set(REQUIRED_LAYERS))

            # Truncated 80-byte archive MUST be rejected.
            trunc_pm = troot / "truncated.pmtiles"
            trunc_pm.write_bytes(raw[:80])
            trunc_res = verify_pmtiles(trunc_pm, expected_sha256=sha)
            self.assertFalse(trunc_res["ok"])
            self.assertIn("error", trunc_res)
            with self.assertRaises(ValueError):
                verify_pmtiles(trunc_pm, strict=True)

            # Bit-flipped last byte MUST be rejected both WITH and WITHOUT expected_sha256!
            corrupt_pm = troot / "corrupted.pmtiles"
            corrupt_pm.write_bytes(raw[:-1] + bytes([raw[-1] ^ 0xFF]))
            self.assertFalse(verify_pmtiles(corrupt_pm, expected_sha256=sha)["ok"])
            self.assertFalse(verify_pmtiles(corrupt_pm)["ok"])

            # Missing required layer rejected.
            missing_layer_res = verify_pmtiles(valid_pm, required_layers=("land", "does_not_exist"))
            self.assertFalse(missing_layer_res["ok"])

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

    def test_verify_pmtiles_rejects_interior_deflate_bitflips_without_zlib_crash(self) -> None:
        tiles = {}
        for z in range(0, 4):
            n = 1 << z
            for x in range(n):
                for y in range(n):
                    tiles[(z, x, y)] = _make_mvt_tile_wire(
                        ["land", "ocean", "boundaries", "places"],
                        pad_bytes=512,
                        seed=f"deflate:{z}/{x}/{y}",
                    )
        meta = {
            "name": "Fixture Global Deflate Robustness Test",
            "description": (
                "Deterministic multi-zoom vector tile archive with leaf directories "
                "used to verify interior deflate corruption handling across every GZIP section."
            ),
            "vector_layers": [
                {"id": layer, "minzoom": 0, "maxzoom": 3, "fields": {"name": "String"}}
                for layer in REQUIRED_LAYERS
            ],
        }
        raw = build_pmtiles_v3(
            tiles,
            metadata=meta,
            bounds=GLOBAL_BOUNDS,
            center=(-45.0, 42.0, 2),
            tile_type=TileType.MVT,
            internal_compression=Compression.GZIP,
            tile_compression=Compression.GZIP,
            force_leaf_threshold=4,
        )
        hdr = PMTilesHeader.unpack(raw[:HEADER_SIZE])
        root_entries = decode_directory(
            raw[hdr.root_dir_offset : hdr.root_dir_offset + hdr.root_dir_length],
            compression=hdr.internal_compression,
        )
        first_leaf = next((e for e in root_entries if e.run_length == 0), None)
        self.assertIsNotNone(first_leaf, "Expected leaf directory with force_leaf_threshold=4")
        assert first_leaf is not None
        leaf_entries = decode_directory(
            raw[hdr.leaf_dirs_offset + first_leaf.offset : hdr.leaf_dirs_offset + first_leaf.offset + first_leaf.length],
            compression=hdr.internal_compression,
        )
        first_tile = next(e for e in leaf_entries if e.run_length > 0)

        sections = (
            ("root_dir", hdr.root_dir_offset, hdr.root_dir_length),
            ("leaf_dir", hdr.leaf_dirs_offset + first_leaf.offset, first_leaf.length),
            ("metadata", hdr.metadata_offset, hdr.metadata_length),
            ("tile_data", hdr.tile_data_offset + first_tile.offset, first_tile.length),
        )
        with tempfile.TemporaryDirectory(prefix="test_m3_zlib_") as tmp:
            troot = Path(tmp)
            for label, off, length in sections:
                mutated = self._flip_deflate_for_zlib_error(raw, off, length)
                bad_pm = troot / f"corrupt_{label}.pmtiles"
                bad_pm.write_bytes(mutated)
                res = verify_pmtiles(bad_pm)
                self.assertFalse(res["ok"], f"{label} deflate corruption unexpectedly accepted: {res}")
                with self.assertRaises(ValueError, msg=f"{label} strict=True must raise ValueError, not zlib.error"):
                    verify_pmtiles(bad_pm, strict=True)

    def test_verify_pmtiles_rejects_forbidden_pierkeeper_metadata(self) -> None:
        tiles = {(0, 0, 0): _make_mvt_tile_wire(["land", "ocean", "boundaries", "places"], pad_bytes=64)}
        base_vls = [{"id": layer, "minzoom": 0, "maxzoom": 0, "fields": {}} for layer in REQUIRED_LAYERS]
        plain_raw = build_pmtiles_v3(
            tiles,
            metadata={"name": "Fixture Global", "source": "PierKeeper legacy export", "vector_layers": base_vls},
            bounds=GLOBAL_BOUNDS,
            center=(-45.0, 42.0, 0),
            tile_type=TileType.MVT,
            internal_compression=Compression.GZIP,
            tile_compression=Compression.GZIP,
        )

        # Also craft an archive with Unicode-escaped \u0070ierkeeper in raw metadata JSON.
        clean_raw = build_pmtiles_v3(
            tiles,
            metadata={"name": "Fixture Global", "vector_layers": base_vls},
            bounds=GLOBAL_BOUNDS,
            center=(-45.0, 42.0, 0),
            tile_type=TileType.MVT,
            internal_compression=Compression.GZIP,
            tile_compression=Compression.GZIP,
        )
        clean_hdr = PMTilesHeader.unpack(clean_raw[:HEADER_SIZE])
        escaped_meta_json = (
            '{"name":"Fixture Global","note":"\\u0070ierkeeper",'
            + '"vector_layers":'
            + json.dumps(base_vls)
            + "}"
        ).encode("utf-8")
        escaped_meta_gz = gzip.compress(escaped_meta_json, mtime=0)
        new_tile_off = clean_hdr.metadata_offset + len(escaped_meta_gz)
        escaped_hdr = dataclasses.replace(
            clean_hdr,
            metadata_length=len(escaped_meta_gz),
            leaf_dirs_offset=new_tile_off,
            tile_data_offset=new_tile_off,
        )
        escaped_raw = (
            escaped_hdr.pack()
            + clean_raw[HEADER_SIZE : clean_hdr.metadata_offset]
            + escaped_meta_gz
            + clean_raw[clean_hdr.tile_data_offset :]
        )

        with tempfile.TemporaryDirectory(prefix="test_m3_pk_") as tmp:
            troot = Path(tmp)
            for label, payload in (("plain", plain_raw), ("unicode_escaped", escaped_raw)):
                pk_pm = troot / f"pk_{label}.pmtiles"
                pk_pm.write_bytes(payload)
                pk_sha = sha256_file(pk_pm)

                res_with_sha = verify_pmtiles(
                    pk_pm,
                    expected_sha256=pk_sha,
                    expected_minzoom=0,
                    expected_maxzoom=0,
                    required_layers=REQUIRED_LAYERS,
                    expected_bounds=GLOBAL_BOUNDS,
                )
                self.assertFalse(res_with_sha["ok"], f"{label} forbidden metadata accepted with matching SHA")
                self.assertIn("pierkeeper", res_with_sha["error"].lower())

                res_nosha = verify_pmtiles(pk_pm)
                self.assertFalse(res_nosha["ok"], f"{label} forbidden metadata accepted without SHA")
                self.assertIn("pierkeeper", res_nosha["error"].lower())

    def test_verify_pmtiles_rejects_lying_header_directory_zoom_bounds(self) -> None:
        meta = {
            "name": "Fixture Global Lying Zoom",
            "vector_layers": [{"id": layer, "minzoom": 0, "maxzoom": 4, "fields": {}} for layer in REQUIRED_LAYERS],
        }
        tiles_0_4 = {
            (0, 0, 0): _make_mvt_tile_wire(["land", "ocean", "boundaries", "places"], pad_bytes=32, seed="z0"),
            (3, 2, 2): _make_mvt_tile_wire(["land", "ocean", "boundaries", "places"], pad_bytes=32, seed="z3"),
            (4, 5, 5): _make_mvt_tile_wire(["land", "ocean", "boundaries", "places"], pad_bytes=32, seed="z4"),
        }
        for x in range(8):
            tiles_0_4.setdefault((3, x, 2), _make_mvt_tile_wire(["land", "ocean"], pad_bytes=32, seed=f"z3_{x}"))
        raw_0_4 = build_pmtiles_v3(
            tiles_0_4,
            metadata=meta,
            bounds=GLOBAL_BOUNDS,
            center=(-45.0, 42.0, 2),
            tile_type=TileType.MVT,
            internal_compression=Compression.GZIP,
            tile_compression=Compression.GZIP,
            force_leaf_threshold=4,
        )
        hdr_0_4 = PMTilesHeader.unpack(raw_0_4[:HEADER_SIZE])
        lying_max_raw = dataclasses.replace(hdr_0_4, max_zoom=3).pack() + raw_0_4[HEADER_SIZE:]

        tiles_2_4 = {
            (2, 1, 1): _make_mvt_tile_wire(["land", "ocean", "boundaries", "places"], pad_bytes=32, seed="z2"),
            (3, 2, 2): _make_mvt_tile_wire(["land", "ocean", "boundaries", "places"], pad_bytes=32, seed="z3"),
            (4, 5, 5): _make_mvt_tile_wire(["land", "ocean", "boundaries", "places"], pad_bytes=32, seed="z4"),
        }
        raw_2_4 = build_pmtiles_v3(
            tiles_2_4,
            metadata=meta,
            bounds=GLOBAL_BOUNDS,
            center=(-45.0, 42.0, 3),
            tile_type=TileType.MVT,
            internal_compression=Compression.GZIP,
            tile_compression=Compression.GZIP,
        )
        hdr_2_4 = PMTilesHeader.unpack(raw_2_4[:HEADER_SIZE])
        lying_min_raw = dataclasses.replace(hdr_2_4, min_zoom=3).pack() + raw_2_4[HEADER_SIZE:]

        with tempfile.TemporaryDirectory(prefix="test_m3_lying_zoom_") as tmp:
            troot = Path(tmp)
            lying_max_pm = troot / "lying_max.pmtiles"
            lying_max_pm.write_bytes(lying_max_raw)
            lying_max_sha = sha256_file(lying_max_pm)

            res_max_noexp = verify_pmtiles(lying_max_pm)
            self.assertFalse(res_max_noexp["ok"])
            self.assertIn("zoom", res_max_noexp["error"].lower())

            res_max_exp = verify_pmtiles(
                lying_max_pm,
                expected_sha256=lying_max_sha,
                expected_minzoom=0,
                expected_maxzoom=3,
                required_layers=REQUIRED_LAYERS,
                expected_bounds=GLOBAL_BOUNDS,
            )
            self.assertFalse(res_max_exp["ok"])

            lying_min_pm = troot / "lying_min.pmtiles"
            lying_min_pm.write_bytes(lying_min_raw)
            lying_min_sha = sha256_file(lying_min_pm)

            res_min_noexp = verify_pmtiles(lying_min_pm)
            self.assertFalse(res_min_noexp["ok"])
            self.assertIn("zoom", res_min_noexp["error"].lower())

            res_min_exp = verify_pmtiles(
                lying_min_pm,
                expected_sha256=lying_min_sha,
                expected_minzoom=3,
                expected_maxzoom=4,
                required_layers=REQUIRED_LAYERS,
                expected_bounds=GLOBAL_BOUNDS,
            )
            self.assertFalse(res_min_exp["ok"])

    def test_verify_pmtiles_enforces_manifest_source_layers_without_required_layers(self) -> None:
        tiles = {(0, 0, 0): _make_mvt_tile_wire(["land", "ocean"], pad_bytes=64)}
        meta = {
            "name": "Fixture Missing Layers",
            "vector_layers": [
                {"id": "land", "minzoom": 0, "maxzoom": 0, "fields": {}},
                {"id": "ocean", "minzoom": 0, "maxzoom": 0, "fields": {}},
            ],
        }
        raw = build_pmtiles_v3(
            tiles,
            metadata=meta,
            bounds=GLOBAL_BOUNDS,
            center=(-45.0, 42.0, 0),
            tile_type=TileType.MVT,
            internal_compression=Compression.GZIP,
            tile_compression=Compression.GZIP,
        )
        with tempfile.TemporaryDirectory(prefix="test_m3_mf_layers_") as tmp:
            troot = Path(tmp)
            pm = troot / "global-basemap.pmtiles"
            pm.write_bytes(raw)
            sha = sha256_file(pm)

            mf_doc = build_global_manifest(sha256=sha, size_bytes=len(raw))
            mf_doc["assets"][0]["minzoom"] = 0
            mf_doc["assets"][0]["maxzoom"] = 0
            mf_path = troot / "manifest.json"
            mf_path.write_text(json.dumps(mf_doc, indent=2), encoding="utf-8")

            res = verify_pmtiles(pm, manifest_path=mf_path)
            self.assertFalse(res["ok"], f"Archive missing manifest source_layers unexpectedly accepted: {res}")
            self.assertIn("boundaries", res["error"])
            self.assertIn("places", res["error"])

    def test_measure_range_pan_telemetry_proves_partial_http_206_reads(self) -> None:
        with tempfile.TemporaryDirectory(prefix="test_m3_tel_") as tmp:
            pm = Path(tmp) / "global-basemap.pmtiles"
            self._build_fixture_archive(pm)
            tel = measure_range_pan_telemetry(
                pm,
                asset_id=ASSET_ID,
                edition="2026-12-16.1",
                filename="global-basemap.pmtiles",
                viewpoints=(
                    ("Mid-Atlantic", -40.0, 42.0, 2),
                    ("Provincetown", -70.184311611, 42.050976855, 3),
                ),
            )
            self.assertTrue(tel["all_206"])
            self.assertTrue(tel["all_tiles_found"])
            self.assertTrue(tel["partial_read_proven"])
            self.assertLess(tel["wire_bytes_transferred"], tel["archive_size_bytes"])
            self.assertGreater(tel["savings_percent"], 0.0)


class CommittedGlobalBasemapArtifactsTests(unittest.TestCase):
    """Validate committed #193 sources.json, telemetry.json, and #191 manifest.json."""

    def test_sources_json_pins_natural_earth_v512_with_sha256s(self) -> None:
        cfg = load_sources(SOURCES_PATH)
        self.assertEqual(cfg["edition"], "v5.1.2")
        self.assertEqual(cfg["commit_sha"], "f1890d9f152c896d250a77557a5751a93d494776")
        self.assertIn("public domain", cfg["license"].lower())
        self.assertIn("natural earth", cfg["attribution"].lower())
        names = {s["name"] for s in cfg["sources"]}
        expected_names = {
            "ne_50m_land",
            "ne_50m_ocean",
            "ne_50m_lakes",
            "ne_10m_geography_marine_polys",
            "ne_50m_admin_0_boundary_lines_land",
            "ne_50m_admin_1_states_provinces_lines",
            "ne_50m_admin_0_countries",
            "ne_50m_populated_places_simple",
        }
        self.assertEqual(names, expected_names)
        for src in cfg["sources"]:
            self.assertRegex(src["sha256"], r"^[0-9a-f]{64}$")
            self.assertGreater(src["size_bytes"], 0)
            self.assertGreater(src["feature_count"], 0)
            self.assertIn("f1890d9f152c896d250a77557a5751a93d494776", src["url"])

    def test_manifest_json_validates_under_191_and_has_zero_pierkeeper(self) -> None:
        self.assertTrue(MANIFEST_PATH.is_file(), f"Missing {MANIFEST_PATH}")
        raw_text = MANIFEST_PATH.read_text(encoding="utf-8")
        self.assertNotIn("pierkeeper", raw_text.lower())

        errors = validate_manifest_file(MANIFEST_PATH, catalog_root=REPO_ROOT)
        self.assertEqual(errors, [], f"Global basemap manifest validation errors: {errors}")

        doc = json.loads(raw_text)
        self.assertEqual(len(doc["assets"]), 1)
        asset = doc["assets"][0]
        self.assertEqual(asset["id"], ASSET_ID)
        self.assertEqual(asset["bounds"], list(GLOBAL_BOUNDS))
        self.assertEqual(asset["minzoom"], GLOBAL_MINZOOM)
        self.assertEqual(asset["maxzoom"], GLOBAL_MAXZOOM)
        self.assertEqual(asset["crs"], "EPSG:3857")
        self.assertEqual(asset["units"], "unitless")
        self.assertEqual(asset["quantity"], "basemap")
        self.assertEqual(asset["source_layers"], list(REQUIRED_LAYERS))
        self.assertEqual(asset["parents"], [{"id": "boundaries.reference", "edition": "2026-12-14.1"}])
        self.assertGreater(asset["size_bytes"], 127)
        self.assertLessEqual(asset["size_bytes"], 150 * 1024 * 1024)
        self.assertRegex(asset["sha256"], r"^[0-9a-f]{64}$")
        self.assertIn("public domain", asset["rights"]["license"].lower())
        self.assertIn("natural earth", asset["rights"]["attribution"].lower())

        # Regenerating manifest dict matches committed schema contract.
        rebuilt = build_global_manifest(
            sha256=asset["sha256"],
            size_bytes=asset["size_bytes"],
            edition=asset["edition"],
        )
        self.assertEqual(rebuilt["assets"][0]["url"], asset["url"])

    def test_telemetry_json_proves_partial_read_and_privacy_hygiene(self) -> None:
        self.assertTrue(TELEMETRY_PATH.is_file(), f"Missing {TELEMETRY_PATH}")
        raw_text = TELEMETRY_PATH.read_text(encoding="utf-8")
        self.assertNotIn("pierkeeper", raw_text.lower())
        self.assertNotIn("/home/", raw_text)
        self.assertNotIn("/tmp/", raw_text)
        self.assertNotIn("127.0.0.1", raw_text)

        tel = json.loads(raw_text)
        self.assertTrue(tel["all_206"])
        self.assertTrue(tel["all_tiles_found"])
        self.assertTrue(tel["partial_read_proven"])
        self.assertLess(tel["bytes_transferred"], tel["archive_size_bytes"])
        self.assertGreater(tel["http_requests"], 1)

        manifest = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))
        asset = manifest["assets"][0]
        self.assertEqual(tel["archive_size_bytes"], asset["size_bytes"])
        self.assertEqual(tel["sha256"], asset["sha256"])


@unittest.skipUnless(_HAS_BUILD_DEPS, "Optional vector-tile build wheels not installed in catalog venv")
class BufferedMvtEncodingRoundTripTests(unittest.TestCase):
    """Exercise genuine buffered EPSG:3857 MVT encoding and deterministic PMTiles v3 writer."""

    def test_buffered_clipping_and_y_orientation_roundtrip(self) -> None:
        import mapbox_vector_tile

        # Polygon spanning across z4 tile seam near (-65, 42) + Provincetown point.
        ocean_poly = project_geojson_geometry_3857(
            {
                "type": "Polygon",
                "coordinates": [[[-80.0, 30.0], [-30.0, 30.0], [-30.0, 55.0], [-80.0, 55.0], [-80.0, 30.0]]],
            }
        )
        ptown_pt = project_geojson_geometry_3857(
            {"type": "Point", "coordinates": [-70.184311611, 42.050976855]}
        )

        _, cx, cy = lonlat_to_zxy(-65.0, 42.0, 4)
        _, px, py = lonlat_to_zxy(-70.184311611, 42.050976855, 4)

        coords = sorted(
            {(4, cx, cy), (4, cx + 1, cy), (4, px, py)},
            key=lambda c: (c[0], c[1], c[2]),
        )
        # Sort by Hilbert tile_id for writer.
        from maps.server.pmtiles import zxy_to_tileid

        coords.sort(key=lambda c: zxy_to_tileid(*c))

        tiles_to_write = []
        for z, x, y in coords:
            mvt = encode_mvt_tile(
                z,
                x,
                y,
                {
                    "ocean": [(ocean_poly, {"kind": "ocean"})],
                    "places": [(ptown_pt, {"name": "Provincetown", "kind": "populated_place"})],
                },
                buffer_pixels=64,
            )
            self.assertGreater(len(mvt), 0)
            tiles_to_write.append((z, x, y, mvt))

        with tempfile.TemporaryDirectory(prefix="test_m3_mvt_rt_") as tmp:
            out_pm = Path(tmp) / "seam-test.pmtiles"
            meta = {
                "name": "Seam Round-Trip Test",
                "vector_layers": [
                    {"id": "ocean", "minzoom": 4, "maxzoom": 4, "fields": {"kind": "String"}},
                    {"id": "places", "minzoom": 4, "maxzoom": 4, "fields": {"name": "String"}},
                ],
            }
            info = write_pmtiles_v3_file(
                out_pm,
                tiles_to_write,
                metadata=meta,
                bounds=(-80.0, 30.0, -30.0, 55.0),
                center=(-65.0, 42.0, 4),
                min_zoom=4,
                max_zoom=4,
            )
            vres = verify_pmtiles(
                out_pm,
                expected_sha256=info["sha256"],
                expected_minzoom=4,
                expected_maxzoom=4,
                required_layers=("ocean", "places"),
            )
            self.assertTrue(vres["ok"], str(vres))

            # Verify buffered seam polygon extends past [0, 4096] extent (no 1px WebGL crack!)
            seam_mvt = read_pmtiles_tile(out_pm, 4, cx, cy, decompress=True)
            self.assertIsNotNone(seam_mvt)
            assert seam_mvt is not None
            decoded_seam = mapbox_vector_tile.decode(seam_mvt)
            ring = decoded_seam["ocean"]["features"][0]["geometry"]["coordinates"][0]
            xs = [pt[0] for pt in ring]
            self.assertLess(min(xs), 0, "Buffered clip should extend < 0 on west seam")
            self.assertGreater(max(xs), 4096, "Buffered clip should extend > 4096 on east seam")

            # Verify non-inverted Y orientation for Provincetown point inside z4 tile.
            ptown_mvt = read_pmtiles_tile(out_pm, 4, px, py, decompress=True)
            assert ptown_mvt is not None
            decoded_pt = mapbox_vector_tile.decode(ptown_mvt)
            self.assertEqual(decoded_pt["places"]["features"][0]["properties"]["name"], "Provincetown")
            qx, qy = decoded_pt["places"]["features"][0]["geometry"]["coordinates"]
            left, bottom, right, top = tile_bounds_3857(4, px, py)
            ex, ey = lonlat_to_3857(-70.184311611, 42.050976855)
            expected_qx = (ex - left) / (right - left) * 4096.0
            expected_qy = (ey - bottom) / (top - bottom) * 4096.0
            self.assertAlmostEqual(qx, expected_qx, delta=2.0)
            self.assertAlmostEqual(qy, expected_qy, delta=2.0)


if __name__ == "__main__":
    unittest.main()
