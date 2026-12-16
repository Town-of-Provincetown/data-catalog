"""Unit and integration tests for #194 New England Protomaps extractor, verifier, and manifest.

Pure-stdlib + ``scripts/catalog/requirements.txt`` compatible at import time so every
coalescing, bbox clipping, verifier corruption, and #191 manifest validation test runs
in CI's catalog venv, while end-to-end HTTP Range extraction tests additionally run when
builder wheels are installed.
"""

from __future__ import annotations

import importlib.util
import inspect
import json
import os
import re
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path

from maps.builders.global_basemap._tiles import (
    inspect_mvt_layer_names,
    lonlat_to_zxy,
    read_pmtiles_metadata,
    read_pmtiles_tile,
    sha256_file,
)
from maps.builders.protomaps_ne import (
    ALL_UPSTREAM_LAYERS,
    ASSET_ID,
    BASEMAP_LAYERS,
    NE_BOUNDS,
    NE_MAXZOOM,
    NE_MINZOOM,
    PROTOMAPS_METADATA_URL,
    PROTOMAPS_PINNED_ARCHIVE_URL,
    build_protomaps_manifest,
    build_protomaps_ne,
    coalesce_byte_ranges,
    enumerate_bbox_tile_ids,
    load_sources,
    validate_pmtiles,
    verify_pmtiles,
)
from maps.builders.protomaps_ne.build import BUILDER_DIR, MANIFEST_PATH, SOURCES_PATH
from maps.server.app import MapsDeliveryApp
from maps.server.config import DeliveryConfig
from maps.server.http_server import MapsDeliveryHTTPServer
from maps.server.pmtiles import (
    Compression,
    TileType,
    build_pmtiles_v3,
    encode_varint,
    zxy_to_tileid,
)
from maps.storage.fs_store import FilesystemObjectStore
from maps.storage.keys import BucketZone
from maps.storage.policy import PrincipalRole
from maps.storage.store import ScopedObjectStore
from maps.validate import validate_manifest_file

REPO_ROOT = Path(__file__).resolve().parents[2]
_HAS_PMTILES_WRITER = importlib.util.find_spec("pmtiles") is not None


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


class ProtomapsHygieneAndContractTests(unittest.TestCase):
    """Verify namespace invariants, verifier signature, and zero PierKeeper references."""

    def test_namespace_invariants_and_verifier_signature(self) -> None:
        self.assertFalse((REPO_ROOT / "maps" / "builders" / "__init__.py").exists())
        self.assertFalse((REPO_ROOT / "tests" / "maps" / "__init__.py").exists())
        self.assertIs(validate_pmtiles, verify_pmtiles)
        sig = inspect.signature(verify_pmtiles)
        for param in ("path", "expected_sha256", "manifest_path"):
            self.assertIn(param, sig.parameters)

    def test_zero_pierkeeper_references_in_builder_and_manifest(self) -> None:
        for file_path in sorted(BUILDER_DIR.rglob("*")):
            if not file_path.is_file():
                continue
            text = file_path.read_text(encoding="utf-8").lower()
            self.assertNotIn(
                "pierkeeper",
                text,
                f"Forbidden 'pierkeeper' reference found in {file_path}",
            )


class CoalescingAndBBoxClippingTests(unittest.TestCase):
    """Verify HTTP Range coalescing and strict New England bbox tile enumeration."""

    def test_coalesce_byte_ranges_respects_gap_and_chunk_limits(self) -> None:
        blobs = [
            (0, 1000),
            (1500, 1000),  # gap 500 <= 1024 -> merge
            (1500, 1000),  # duplicate -> deduped
            (5000, 2000),  # gap 2500 > 1024 -> split
            (7200, 2000),  # gap 200 <= 1024, merged 4200 > 4000 -> split
        ]
        spans = coalesce_byte_ranges(blobs, max_gap=1024, max_chunk=4000)
        self.assertEqual(len(spans), 3)
        self.assertEqual((spans[0].start, spans[0].end, spans[0].blobs), (0, 2500, ((0, 1000), (1500, 1000))))
        self.assertEqual((spans[1].start, spans[1].end, spans[1].blobs), (5000, 7000, ((5000, 2000),)))
        self.assertEqual((spans[2].start, spans[2].end, spans[2].blobs), (7200, 9200, ((7200, 2000),)))
        self.assertEqual(coalesce_byte_ranges([]), [])

    def test_ne_bbox_tile_enumeration_strict_inside_outside_hygiene(self) -> None:
        ids = enumerate_bbox_tile_ids(NE_BOUNDS, 0, 12)
        self.assertEqual(ids, sorted(set(ids)), "Hilbert tile IDs must be strictly ascending and unique")
        id_set = set(ids)

        # Cape Cod Bay z8 and Provincetown z0, z9, z10, z12 MUST be included.
        self.assertIn(zxy_to_tileid(*lonlat_to_zxy(-70.35, 41.92, 8)), id_set)
        for z in (0, 9, 10, 12):
            self.assertIn(zxy_to_tileid(*lonlat_to_zxy(-70.184311611, 42.050976855, z)), id_set)

        # Far-outside mid-Atlantic and West Coast z12 tiles MUST be excluded.
        self.assertNotIn(zxy_to_tileid(*lonlat_to_zxy(-40.0, 42.0, 12)), id_set)
        self.assertNotIn(zxy_to_tileid(*lonlat_to_zxy(-120.0, 35.0, 12)), id_set)


class VerifierRejectionTests(unittest.TestCase):
    """Mirror Tier 2 corruption & truncation probes against protomaps_ne.verify_pmtiles."""

    def test_verify_pmtiles_accepts_valid_and_rejects_truncated_and_bitflipped(self) -> None:
        ptown_z0 = (0, 0, 0)
        ccb_z8 = lonlat_to_zxy(-70.35, 41.92, 8)
        ptown_z12 = lonlat_to_zxy(-70.184311611, 42.050976855, 12)
        tiles = {
            ptown_z0: _make_mvt_tile(BASEMAP_LAYERS, "z0"),
            ccb_z8: _make_mvt_tile(BASEMAP_LAYERS, "ccb8"),
            ptown_z12: _make_mvt_tile(BASEMAP_LAYERS, "pt12"),
        }
        meta = {
            "name": "Fixture NE",
            "vector_layers": [{"id": lyr, "minzoom": 0, "maxzoom": 12, "fields": {}} for lyr in BASEMAP_LAYERS],
        }
        raw = build_pmtiles_v3(
            tiles,
            metadata=meta,
            bounds=NE_BOUNDS,
            center=(-70.1846, 42.0528, 10),
            tile_type=TileType.MVT,
            internal_compression=Compression.GZIP,
            tile_compression=Compression.GZIP,
        )

        with tempfile.TemporaryDirectory(prefix="test_194_ver_") as tmp:
            troot = Path(tmp)
            valid_pm = troot / "valid.pmtiles"
            trunc_pm = troot / "truncated.pmtiles"
            corrupt_pm = troot / "corrupted.pmtiles"
            valid_pm.write_bytes(raw)
            trunc_pm.write_bytes(raw[:80])
            corrupt_pm.write_bytes(raw[:-1] + bytes([raw[-1] ^ 0xFF]))
            sha = sha256_file(valid_pm)

            mf_doc = build_protomaps_manifest(sha256=sha, size_bytes=len(raw))
            mf_doc["assets"][0]["maxzoom"] = 12
            mf_path = troot / "manifest.json"
            mf_path.write_text(json.dumps(mf_doc, indent=2), encoding="utf-8")

            ok_res = verify_pmtiles(valid_pm, expected_sha256=sha, manifest_path=mf_path)
            self.assertTrue(ok_res["ok"], str(ok_res))

            trunc_res = verify_pmtiles(trunc_pm, expected_sha256=sha, manifest_path=mf_path)
            self.assertFalse(trunc_res["ok"])

            corrupt_res = verify_pmtiles(corrupt_pm, expected_sha256=sha, manifest_path=mf_path)
            self.assertFalse(corrupt_res["ok"])

            # Bit-flipped archive rejected even WITHOUT sha256/manifest!
            corrupt_nosha = verify_pmtiles(corrupt_pm)
            self.assertFalse(corrupt_nosha["ok"])

    def test_verify_and_cli_reject_archive_missing_roads_and_boundaries(self) -> None:
        subset_layers = ("earth", "water", "places")
        ptown_z0 = (0, 0, 0)
        ptown_z14 = lonlat_to_zxy(-70.184311611, 42.050976855, 14)
        tiles = {
            ptown_z0: _make_mvt_tile(subset_layers, "z0"),
            ptown_z14: _make_mvt_tile(subset_layers, "pt14"),
        }
        meta = {
            "name": "Fixture NE Incomplete Layers",
            "vector_layers": [
                {"id": lyr, "minzoom": 0, "maxzoom": 14, "fields": {}} for lyr in subset_layers
            ],
        }
        raw = build_pmtiles_v3(
            tiles,
            metadata=meta,
            bounds=NE_BOUNDS,
            center=(-70.1846, 42.0528, 10),
            tile_type=TileType.MVT,
            internal_compression=Compression.GZIP,
            tile_compression=Compression.GZIP,
        )
        with tempfile.TemporaryDirectory(prefix="test_194_missing_layers_") as tmp:
            troot = Path(tmp)
            pm = troot / "protomaps-new-england.pmtiles"
            pm.write_bytes(raw)
            sha = sha256_file(pm)

            mf_doc = build_protomaps_manifest(sha256=sha, size_bytes=len(raw))
            mf_path = troot / "manifest.json"
            mf_path.write_text(json.dumps(mf_doc, indent=2), encoding="utf-8")

            # Also build a manifest stripped to 3 layers to confirm CLI itself enforces all 5 BASEMAP_LAYERS.
            mf_3_doc = build_protomaps_manifest(sha256=sha, size_bytes=len(raw))
            mf_3_doc["assets"][0]["source_layers"] = list(subset_layers)
            mf_3_path = troot / "manifest_3layers.json"
            mf_3_path.write_text(json.dumps(mf_3_doc, indent=2), encoding="utf-8")

            res_direct = validate_pmtiles(
                pm,
                expected_sha256=sha,
                expected_minzoom=NE_MINZOOM,
                expected_maxzoom=NE_MAXZOOM,
                required_layers=BASEMAP_LAYERS,
                expected_bounds=NE_BOUNDS,
            )
            self.assertFalse(res_direct["ok"])
            self.assertIn("roads", res_direct["error"])
            self.assertIn("boundaries", res_direct["error"])

            res_manifest = validate_pmtiles(pm, manifest_path=mf_path)
            self.assertFalse(res_manifest["ok"])
            self.assertIn("roads", res_manifest["error"])
            self.assertIn("boundaries", res_manifest["error"])

            env = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1"}
            for m_path in (mf_path, mf_3_path):
                proc = subprocess.run(
                    [
                        sys.executable,
                        "-B",
                        "-m",
                        "maps.builders.protomaps_ne",
                        "verify",
                        "--archive",
                        str(pm),
                        "--manifest",
                        str(m_path),
                    ],
                    cwd=REPO_ROOT,
                    env=env,
                    capture_output=True,
                    text=True,
                    check=False,
                )
                self.assertNotEqual(proc.returncode, 0, f"CLI accepted incomplete archive: {proc.stdout}")
                payload = json.loads(proc.stdout)
                self.assertFalse(payload["ok"])
                self.assertIn("roads", payload["error"])
                self.assertIn("boundaries", payload["error"])

    def test_verify_and_cli_reject_pierkeeper_metadata_even_with_matching_sha(self) -> None:
        ptown_z0 = (0, 0, 0)
        ptown_z14 = lonlat_to_zxy(-70.184311611, 42.050976855, 14)
        tiles = {
            ptown_z0: _make_mvt_tile(BASEMAP_LAYERS, "z0"),
            ptown_z14: _make_mvt_tile(BASEMAP_LAYERS, "pt14"),
        }
        meta = {
            "name": "Fixture NE Forbidden Metadata",
            "attribution": "Derived from PierKeeper legacy bundle",
            "vector_layers": [
                {"id": lyr, "minzoom": 0, "maxzoom": 14, "fields": {}} for lyr in BASEMAP_LAYERS
            ],
        }
        raw = build_pmtiles_v3(
            tiles,
            metadata=meta,
            bounds=NE_BOUNDS,
            center=(-70.1846, 42.0528, 10),
            tile_type=TileType.MVT,
            internal_compression=Compression.GZIP,
            tile_compression=Compression.GZIP,
        )
        with tempfile.TemporaryDirectory(prefix="test_194_pk_") as tmp:
            troot = Path(tmp)
            pm = troot / "protomaps-new-england.pmtiles"
            pm.write_bytes(raw)
            sha = sha256_file(pm)

            mf_doc = build_protomaps_manifest(sha256=sha, size_bytes=len(raw))
            mf_path = troot / "manifest.json"
            mf_path.write_text(json.dumps(mf_doc, indent=2), encoding="utf-8")

            res_sha = validate_pmtiles(
                pm,
                expected_sha256=sha,
                expected_minzoom=NE_MINZOOM,
                expected_maxzoom=NE_MAXZOOM,
                required_layers=BASEMAP_LAYERS,
                expected_bounds=NE_BOUNDS,
            )
            self.assertFalse(res_sha["ok"])
            self.assertIn("pierkeeper", res_sha["error"].lower())

            res_nosha = validate_pmtiles(pm)
            self.assertFalse(res_nosha["ok"])
            self.assertIn("pierkeeper", res_nosha["error"].lower())

            env = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1"}
            proc = subprocess.run(
                [
                    sys.executable,
                    "-B",
                    "-m",
                    "maps.builders.protomaps_ne",
                    "verify",
                    "--archive",
                    str(pm),
                    "--manifest",
                    str(mf_path),
                ],
                cwd=REPO_ROOT,
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertNotEqual(proc.returncode, 0, f"CLI accepted pierkeeper metadata: {proc.stdout}")
            payload = json.loads(proc.stdout)
            self.assertFalse(payload["ok"])
            self.assertIn("pierkeeper", payload["error"].lower())


@unittest.skipUnless(_HAS_PMTILES_WRITER, "Optional pmtiles writer wheel not installed in catalog venv")
class LocalCoalescedRangeExtractionTests(unittest.TestCase):
    """End-to-end test of build_protomaps_ne against a local HTTP Range delivery server."""

    def test_coalesced_range_extract_basemap_and_all_modes_with_leaf_dirs(self) -> None:
        # Build a multi-zoom upstream archive containing inside-NE and outside-NE tiles,
        # forcing leaf directories to exercise _resolve_directory_targets leaf traversal!
        ptown_z0 = (0, 0, 0)
        ccb_z8 = lonlat_to_zxy(-70.35, 41.92, 8)
        ptown_z12 = lonlat_to_zxy(-70.184311611, 42.050976855, 12)
        atlantic_z12 = lonlat_to_zxy(-40.0, 42.0, 12)
        west_z12 = lonlat_to_zxy(-120.0, 35.0, 12)

        tiles = {
            ptown_z0: _make_mvt_tile(ALL_UPSTREAM_LAYERS, "z0"),
            ccb_z8: _make_mvt_tile(ALL_UPSTREAM_LAYERS, "ccb8"),
            ptown_z12: _make_mvt_tile(ALL_UPSTREAM_LAYERS, "pt12"),
            atlantic_z12: _make_mvt_tile(ALL_UPSTREAM_LAYERS, "atl12"),
            west_z12: _make_mvt_tile(ALL_UPSTREAM_LAYERS, "west12"),
        }
        # Add extra z12 tiles around Provincetown so force_leaf_threshold=4 creates multiple leaf dirs.
        for dx in range(-2, 3):
            for dy in range(-2, 3):
                coord = (12, ptown_z12[1] + dx, ptown_z12[2] + dy)
                tiles.setdefault(coord, _make_mvt_tile(ALL_UPSTREAM_LAYERS, f"nb_{dx}_{dy}"))

        upstream_meta = {
            "name": "Synthetic Protomaps Upstream",
            "vector_layers": [
                {"id": lyr, "minzoom": 0, "maxzoom": 15, "fields": {"kind": "String"}}
                for lyr in ALL_UPSTREAM_LAYERS
            ],
        }
        upstream_bytes = build_pmtiles_v3(
            tiles,
            metadata=upstream_meta,
            bounds=(-180.0, -85.0511, 180.0, 85.0511),
            center=(-70.1846, 42.0528, 8),
            tile_type=TileType.MVT,
            internal_compression=Compression.GZIP,
            tile_compression=Compression.GZIP,
            force_leaf_threshold=4,
        )

        with tempfile.TemporaryDirectory(prefix="test_194_extract_") as tmp:
            troot = Path(tmp)
            pub_dir = troot / "published"
            rel = "editions/upstream.protomaps/2026-12-16.1/upstream.pmtiles"
            up_file = pub_dir / rel
            up_file.parent.mkdir(parents=True, exist_ok=True)
            up_file.write_bytes(upstream_bytes)

            store = ScopedObjectStore(
                FilesystemObjectStore(pub_dir, zone=BucketZone.PUBLISHED),
                zone=BucketZone.PUBLISHED,
                role=PrincipalRole.DELIVERY,
            )
            srv = MapsDeliveryHTTPServer(
                MapsDeliveryApp(store, DeliveryConfig(host="127.0.0.1", port=1, env="development")),
                host="127.0.0.1",
                port=0,
            )
            th = threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
            th.start()
            try:
                src_url = f"{srv.base_url}/v1/maps/{rel}"

                # 1. Default --layers basemap mode: strips buildings/pois/landuse/landcover losslessly.
                out_base = troot / "ne-basemap.pmtiles"
                res_base = build_protomaps_ne(
                    out_base,
                    source_url=src_url,
                    min_zoom=0,
                    max_zoom=12,
                    layers_mode="basemap",
                    fetch_workers=2,
                    filter_workers=1,
                    verify_clipping=True,
                )
                self.assertTrue(res_base["ok"])
                self.assertGreater(res_base["leaf_dir_fetches"], 0)
                self.assertEqual(set(res_base["verification"]["vector_layers"]), set(BASEMAP_LAYERS))

                meta_base = read_pmtiles_metadata(out_base)
                self.assertNotIn("pierkeeper", json.dumps(meta_base).lower())
                self.assertEqual(set(vl["id"] for vl in meta_base["vector_layers"]), set(BASEMAP_LAYERS))

                pt_tile = read_pmtiles_tile(out_base, *ptown_z12, decompress=True)
                self.assertIsNotNone(pt_tile)
                assert pt_tile is not None
                self.assertEqual(set(inspect_mvt_layer_names(pt_tile)), set(BASEMAP_LAYERS))

                # Outside-NE tiles strictly clipped out.
                self.assertIsNone(read_pmtiles_tile(out_base, *atlantic_z12))
                self.assertIsNone(read_pmtiles_tile(out_base, *west_z12))

                # 2. --layers all mode: retains all 9 upstream layers bit-for-bit verbatim.
                out_all = troot / "ne-all.pmtiles"
                res_all = build_protomaps_ne(
                    out_all,
                    source_url=src_url,
                    min_zoom=0,
                    max_zoom=12,
                    layers_mode="all",
                    fetch_workers=2,
                    verify_clipping=True,
                )
                self.assertTrue(res_all["ok"])
                self.assertEqual(set(res_all["verification"]["vector_layers"]), set(ALL_UPSTREAM_LAYERS))
                pt_all = read_pmtiles_tile(out_all, *ptown_z12, decompress=True)
                self.assertEqual(pt_all, tiles[ptown_z12])
            finally:
                srv.shutdown()
                srv.server_close()
                th.join(timeout=5.0)


class CommittedProtomapsArtifactsTests(unittest.TestCase):
    """Validate committed #194 sources.json and #191 manifest.json."""

    def test_sources_json_pins_protomaps_dev_metadata_and_20261216(self) -> None:
        cfg = load_sources(SOURCES_PATH)
        self.assertEqual(cfg["metadata_url"], PROTOMAPS_METADATA_URL)
        self.assertNotIn("build-metadata.protomaps.com", json.dumps(cfg))
        self.assertEqual(cfg["archive_key"], "20261216.pmtiles")
        self.assertEqual(cfg["archive_url"], PROTOMAPS_PINNED_ARCHIVE_URL)
        self.assertEqual(cfg["basemaps_version"], "4.15.2")
        self.assertEqual(cfg["osm_replication_time"], "2026-12-16T04:00:00Z")
        self.assertEqual(
            cfg["upstream_checksums"]["b3sum"],
            "12068adc9104c21591250a8a67d160bfc7eeeed40f7b32079a8b48fd069aec0a",
        )
        self.assertEqual(cfg["upstream_checksums"]["md5sum"], "ndJMbrsE4YNlV+DHLsT0jQ==")
        self.assertEqual(cfg["target_bounds"], list(NE_BOUNDS))
        self.assertEqual(cfg["minzoom"], NE_MINZOOM)
        self.assertEqual(cfg["maxzoom"], NE_MAXZOOM)
        self.assertIn("odbl", cfg["license"].lower())
        self.assertIn("openstreetmap", cfg["attribution"].lower())
        self.assertGreaterEqual(len(cfg.get("regeneration_steps") or []), 3)

    def test_manifest_json_validates_under_191_with_odbl_and_zero_pierkeeper(self) -> None:
        self.assertTrue(MANIFEST_PATH.is_file(), f"Missing {MANIFEST_PATH}")
        raw_text = MANIFEST_PATH.read_text(encoding="utf-8")
        self.assertNotIn("pierkeeper", raw_text.lower())

        errors = validate_manifest_file(MANIFEST_PATH, catalog_root=REPO_ROOT)
        self.assertEqual(errors, [], f"Protomaps NE manifest validation errors: {errors}")

        doc = json.loads(raw_text)
        self.assertEqual(len(doc["assets"]), 1)
        asset = doc["assets"][0]
        self.assertEqual(asset["id"], ASSET_ID)
        self.assertEqual(asset["bounds"], list(NE_BOUNDS))
        self.assertEqual(asset["minzoom"], NE_MINZOOM)
        self.assertEqual(asset["maxzoom"], NE_MAXZOOM)
        self.assertEqual(asset["crs"], "EPSG:3857")
        self.assertEqual(asset["units"], "unitless")
        self.assertEqual(asset["quantity"], "basemap")
        self.assertEqual(asset["source_layers"], list(BASEMAP_LAYERS))
        self.assertEqual(asset["parents"], [{"id": "boundaries.municipal", "edition": "2026-12-14.1"}])
        self.assertGreater(asset["size_bytes"], 127)
        self.assertRegex(asset["sha256"], r"^[0-9a-f]{64}$")
        self.assertIn("odbl", asset["rights"]["license"].lower())
        self.assertIn("openstreetmap", asset["rights"]["attribution"].lower())


if __name__ == "__main__":
    unittest.main()
