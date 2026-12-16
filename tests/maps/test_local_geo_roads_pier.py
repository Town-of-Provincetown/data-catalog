"""Unit and integration tests for #198 Roads, Paths, Pier Geometry, and Coastal Structures."""

from __future__ import annotations

import copy
import gzip
import json
import tempfile
import unittest
from pathlib import Path

from shapely.geometry import shape

from maps.builders.buildings.mvt import decode_mvt_tile, lonlat_to_tile_xy
from maps.builders.roads_pier import (
    MACMILLAN_ROADS_BASELINE,
    build_label_dedup_config,
    build_roads_pier,
    classify_massdot_road,
    filter_public_pier_features,
    format_street_name,
    haversine_ft,
    is_excluded_private_feature,
    sanitize_public_label,
)
from maps.server.pmtiles import (
    Compression,
    PMTilesHeader,
    TileType,
    decode_directory,
    find_tile_entry,
    zxy_to_tileid,
)
from maps.validate import validate_manifest, validate_manifest_file

ROOT = Path(__file__).resolve().parents[2]
ROADS_PIER_DIR = ROOT / "maps" / "builders" / "roads_pier"
PTOWN_BBOX = (-70.30, 42.00, -70.10, 42.10)


def _iter_lonlat(coords: object) -> list[tuple[float, float]]:
    if isinstance(coords, (list, tuple)) and len(coords) >= 2 and isinstance(coords[0], (int, float)):
        return [(float(coords[0]), float(coords[1]))]
    out: list[tuple[float, float]] = []
    if isinstance(coords, (list, tuple)):
        for item in coords:
            out.extend(_iter_lonlat(item))
    return out


class RoadsPierSanitizationAndExclusionTests(unittest.TestCase):
    """Verify label sanitization, road classification, and private/telemetry asset filtering."""

    def test_unnamed_and_sentinel_labels_become_none(self) -> None:
        for bad in (None, "", "  ", "undefined", "UNDEFINED", "null", "NULL", "nan", "NaN", "none", "None"):
            self.assertIsNone(sanitize_public_label(bad), f"Expected None for {bad!r}")
        self.assertEqual(sanitize_public_label("  Province Lands Bike Trail "), "Province Lands Bike Trail")
        self.assertEqual(format_street_name("COMMERCIAL STREET"), "Commercial St")
        self.assertEqual(format_street_name("ROUTE 6"), "Route 6")
        self.assertEqual(format_street_name("BRADFORD STREET EXTENSION"), "Bradford Street Ext")
        self.assertIsNone(format_street_name("undefined"))

    def test_massdot_road_classification(self) -> None:
        self.assertEqual(classify_massdot_road({"STREETNAME": "ROUTE 6", "RT_NUMBER": "6"}), "route6")
        self.assertEqual(classify_massdot_road({"STREETNAME": "COMMERCIAL STREET", "CLASS": 5}), "commercial")
        self.assertEqual(classify_massdot_road({"STREETNAME": "BRADFORD STREET", "CLASS": 3}), "arterial")
        self.assertEqual(classify_massdot_road({"STREETNAME": "STABLE PATH", "CLASS": 5}), "local")

    def test_private_operational_and_telemetry_features_stripped(self) -> None:
        injected_private = [
            {
                "type": "Feature",
                "id": "west" + "_float_1w",
                "properties": {
                    "feature_id": "west" + "_float_1w",
                    "category": "west" + "_float",
                    "name": "Private Slip",
                },
                "geometry": {"type": "Point", "coordinates": [-70.184, 42.051]},
            },
            {
                "type": "Feature",
                "id": "deck_mac16" + "_wharf",
                "properties": {"feature_id": "deck_mac16" + "_wharf", "category": "pier_deck"},
                "geometry": {"type": "Point", "coordinates": [-70.184, 42.051]},
            },
            {
                "type": "Feature",
                "id": "pump_1",
                "properties": {
                    "feature_id": "pump_1",
                    "sensor" + "_id": "scada" + ":pier/pump1",
                    "category": "mechanical",
                },
                "geometry": {"type": "Point", "coordinates": [-70.184, 42.051]},
            },
            {
                "type": "Feature",
                "id": "trail_steward",
                "properties": {
                    "feature_id": "trail_steward",
                    "own" + "er": "PRIVATE PARCEL",
                    "category": "trail",
                },
                "geometry": {"type": "Point", "coordinates": [-70.184, 42.051]},
            },
        ]
        public_feat = {
            "type": "Feature",
            "id": "ctrl_A",
            "properties": {
                "feature_id": "ctrl_A",
                "name": "BCE Control Point A",
                "category": "control_point",
                "x_pier_ft": 106.08,
                "station_ft": 606.29,
            },
            "geometry": {"type": "Point", "coordinates": [-70.1831721, 42.0506425]},
        }
        for bad_feat in injected_private:
            self.assertTrue(is_excluded_private_feature(bad_feat))
        self.assertFalse(is_excluded_private_feature(public_feat))

        filtered = filter_public_pier_features([*injected_private, public_feat])
        self.assertEqual(len(filtered), 1)
        self.assertEqual(filtered[0]["properties"]["feature_id"], "ctrl_A")


class RoadsPierCheckedInAndBuilderTests(unittest.TestCase):
    """Verify checked-in #198 artifacts, offline PMTiles build, MVT decode, and #191 validation."""

    def test_checked_in_manifest_validates_and_rejects_restricted_parents(self) -> None:
        manifest_path = ROADS_PIER_DIR / "manifest.json"
        errors = validate_manifest_file(manifest_path, catalog_root=ROOT)
        self.assertEqual(errors, [], f"roads_pier manifest failed validation: {errors}")

        mf = json.loads(manifest_path.read_text(encoding="utf-8"))
        asset = mf["assets"][0]
        self.assertEqual(asset["id"], "local.roads-pier")
        self.assertEqual(asset["minzoom"], 11)
        self.assertGreaterEqual(asset["maxzoom"], 14)
        self.assertEqual(asset["maxzoom"], 17)

        attr = asset["rights"]["attribution"].lower()
        self.assertIn("massdot", attr)
        self.assertIn("openstreetmap", attr)
        self.assertIn("provincetown", attr)

        parent_ids = {p["id"] for p in asset["parents"]}
        self.assertEqual(parent_ids, {"infrastructure.roads", "infrastructure.pier", "coast.structures"})

        # Restricted infrastructure/telemetry parents MUST be rejected cleanly by #191 validator
        for restricted_id in (
            "infrastructure.asset" + "-registry",
            "operations.asset" + "-status",
        ):
            mutated = copy.deepcopy(mf)
            mutated["assets"][0]["parents"].append({"id": restricted_id, "edition": "2026-12-14.1"})
            mut_errors = validate_manifest(mutated, catalog_root=ROOT)
            self.assertTrue(mut_errors, f"Expected restricted parent {restricted_id!r} to be rejected")

    def test_checked_in_geojson_validity_counts_alignment_and_zero_forbidden_tokens(self) -> None:
        geojson_path = ROADS_PIER_DIR / "roads_pier.geojson"
        summary_path = ROADS_PIER_DIR / "roads_summary.json"
        residual_path = ROADS_PIER_DIR / "residual_report.json"
        dedup_path = ROADS_PIER_DIR / "label_dedup_config.json"

        # 1. Zero forbidden substrings across all checked-in data files under roads_pier/
        forbidden = (
            "infrastructure.asset" + "-registry",
            "operations.asset" + "-status",
            "west" + "_float",
            "deck_mac16" + "_wharf",
            "west" + "_float_1w",
            "scada" + ":",
        )
        for path in (ROADS_PIER_DIR / "manifest.json", geojson_path, summary_path, residual_path, dedup_path):
            raw_low = path.read_text(encoding="utf-8").lower()
            for tok in forbidden:
                self.assertNotIn(tok, raw_low, f"Forbidden token {tok!r} found in {path.name}")

        # 2. Exact count parity (785 roads, 70 pier bents, 6 coastal structures)
        summary = json.loads(summary_path.read_text(encoding="utf-8"))
        self.assertEqual(summary["road_segments_total"], MACMILLAN_ROADS_BASELINE["road_segments_total"])
        self.assertEqual(summary["road_class_counts"], MACMILLAN_ROADS_BASELINE["road_class_counts"])
        self.assertEqual(summary["pier_bents"], MACMILLAN_ROADS_BASELINE["pier_bents"])
        self.assertEqual(summary["pier_features_total"], MACMILLAN_ROADS_BASELINE["pier_features_total"])
        self.assertEqual(summary["coastal_structures"], MACMILLAN_ROADS_BASELINE["coastal_structures"])
        self.assertTrue(summary["count_parity_exact"])

        # 3. Every geometry passes Shapely is_valid, non-empty, inside Provincetown bounds, no literal null/undefined names
        fc = json.loads(geojson_path.read_text(encoding="utf-8"))
        features = fc["features"]
        self.assertEqual(len(features), 785 + 93 + 6)

        cp_doc = json.loads((ROOT / "standards" / "reference" / "control-points.json").read_text(encoding="utf-8"))
        cp_by_id = {p["id"]: p for p in cp_doc["control_points"]}
        origin_lon, origin_lat = cp_by_id["macmillan_pier_origin"]["epsg4326_lonlat"]
        thead_lon, thead_lat = cp_by_id["macmillan_pier_t_head"]["epsg4326_lonlat"]

        min_origin_ft = float("inf")
        min_thead_ft = float("inf")
        has_commercial = False
        has_breakwater = False
        has_null_name = False

        for feat in features:
            props = feat["properties"]
            geom = shape(feat["geometry"])
            self.assertFalse(geom.is_empty)
            self.assertTrue(geom.is_valid, f"Invalid geometry on feature {props.get('id')}")
            w, s, e, n = geom.bounds
            self.assertGreaterEqual(w, PTOWN_BBOX[0])
            self.assertLessEqual(e, PTOWN_BBOX[2])
            self.assertGreaterEqual(s, PTOWN_BBOX[1])
            self.assertLessEqual(n, PTOWN_BBOX[3])

            if props.get("name") is None:
                has_null_name = True
            for k in ("name", "label", "street_name", "road_name", "oneway"):
                val = props.get(k)
                if isinstance(val, str):
                    self.assertNotIn(val.strip().lower(), ("undefined", "null", "nan", "none"))

            if props.get("cls") == "commercial":
                has_commercial = True
            if props.get("category") in ("breakwater", "dike"):
                has_breakwater = True

            if props.get("layer") == "pier":
                for vlon, vlat in _iter_lonlat(feat["geometry"]["coordinates"]):
                    min_origin_ft = min(min_origin_ft, haversine_ft(vlon, vlat, origin_lon, origin_lat))
                    min_thead_ft = min(min_thead_ft, haversine_ft(vlon, vlat, thead_lon, thead_lat))

        self.assertTrue(has_commercial)
        self.assertTrue(has_breakwater)
        self.assertTrue(has_null_name, "Expected unnamed paths/roads to use explicit JSON null name")
        self.assertLessEqual(min_origin_ft, 15.0, f"Pier origin vertex drift {min_origin_ft:.2f} ft > 15 ft")
        self.assertLessEqual(min_thead_ft, 50.0, f"Pier T-head vertex drift {min_thead_ft:.2f} ft > 50 ft")

        # 4. Label dedup config enforces text-allow-overlap: false everywhere
        dedup = json.loads(dedup_path.read_text(encoding="utf-8"))
        self.assertEqual(dedup, build_label_dedup_config())
        self.assertNotIn('"text-allow-overlap":true', dedup_path.read_text(encoding="utf-8").replace(" ", "").lower())
        for layer_cfg in dedup["label_layers"]:
            self.assertIs(layer_cfg["layout"]["text-allow-overlap"], False)

        # 5. Residual report passes control-point tolerances
        residuals = json.loads(residual_path.read_text(encoding="utf-8"))
        self.assertTrue(residuals["bce_pier_control_network"]["within_tolerance"])
        self.assertLessEqual(residuals["bce_pier_control_network"]["max_error_ft"], 0.05)
        self.assertTrue(residuals["pier_alignment"]["macmillan_pier_origin"]["within_tolerance"])
        self.assertTrue(residuals["pier_alignment"]["macmillan_pier_t_head"]["within_tolerance"])

    def test_offline_builder_pmtiles_v3_and_mvt_round_trip(self) -> None:
        with tempfile.TemporaryDirectory(prefix="ptown_roads_pier_test_") as tmp:
            res = build_roads_pier(mode="offline", out_dir=Path(tmp), catalog_root=ROOT)
            self.assertEqual(res["road_segments_total"], 785)
            self.assertEqual(res["pier_bents"], 70)
            self.assertEqual(res["coastal_structures"], 6)

            # Checked-in manifest SHA-256 and byte length must match deterministic offline build
            checked_manifest = json.loads((ROADS_PIER_DIR / "manifest.json").read_text(encoding="utf-8"))
            self.assertEqual(res["pmtiles_sha256"], checked_manifest["assets"][0]["sha256"])
            self.assertEqual(res["pmtiles_size_bytes"], checked_manifest["assets"][0]["size_bytes"])

            archive = Path(res["pmtiles_path"]).read_bytes()
            hdr = PMTilesHeader.unpack(archive)
            self.assertEqual(hdr.tile_type, TileType.MVT)
            self.assertEqual(hdr.internal_compression, Compression.GZIP)
            self.assertEqual(hdr.tile_compression, Compression.GZIP)
            self.assertEqual(hdr.min_zoom, 11)
            self.assertEqual(hdr.max_zoom, 17)
            self.assertGreater(hdr.addressed_tiles_count, 10)

            root_entries = decode_directory(
                archive[hdr.root_dir_offset : hdr.root_dir_offset + hdr.root_dir_length],
                compression=hdr.internal_compression,
            )

            # Decode z14 tile covering MacMillan Pier and Commercial St waterfront
            fx, fy = lonlat_to_tile_xy(-70.184311611, 42.050976855, 14)
            entry = find_tile_entry(root_entries, zxy_to_tileid(14, int(fx), int(fy)))
            self.assertIsNotNone(entry)
            assert entry is not None
            raw_tile = archive[
                hdr.tile_data_offset + entry.offset : hdr.tile_data_offset + entry.offset + entry.length
            ]
            layers = decode_mvt_tile(gzip.decompress(raw_tile))
            self.assertIn("roads", layers)
            self.assertIn("pier", layers)
            self.assertIn("coastal_structures", layers)
            self.assertTrue(
                any(f["properties"].get("cls") == "commercial" for f in layers["roads"]["features"]),
                "Expected Commercial St in z14 waterfront tile",
            )
            self.assertTrue(
                any(f["properties"].get("category") == "pier_deck" for f in layers["pier"]["features"]),
                "Expected pier_deck in z14 waterfront tile",
            )

            # Decode z13 tile covering Province Lands Bike Trail to confirm trails layer
            tfx, tfy = lonlat_to_tile_xy(-70.215, 42.075, 13)
            t_entry = find_tile_entry(root_entries, zxy_to_tileid(13, int(tfx), int(tfy)))
            self.assertIsNotNone(t_entry)
            assert t_entry is not None
            t_raw = archive[
                hdr.tile_data_offset + t_entry.offset : hdr.tile_data_offset + t_entry.offset + t_entry.length
            ]
            t_layers = decode_mvt_tile(gzip.decompress(t_raw))
            self.assertIn("trails", t_layers)
            self.assertGreater(len(t_layers["trails"]["features"]), 0)


if __name__ == "__main__":
    unittest.main()
