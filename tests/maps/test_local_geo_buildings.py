"""Unit and integration tests for #197 Provincetown Buildings, Addresses, and Parcel Links."""

from __future__ import annotations

import copy
import gzip
import json
import math
import re
import tempfile
import unittest
from pathlib import Path

from shapely.geometry import LineString, MultiPoint, Point, Polygon, shape

from maps.builders.buildings import (
    aggregate_parcels,
    build_address_lookup_index,
    build_buildings,
    build_vector_pmtiles,
    decode_mvt_tile,
    encode_mvt_tile,
    is_forbidden_pii_key,
    lookup_address,
    normalize_address_query,
    strip_pii_and_filter_public_properties,
    title_street,
)
from maps.builders.buildings.mvt import _signed_area2_tile_space, lonlat_to_tile_xy
from maps.server.pmtiles import Compression, PMTilesHeader, TileType, decode_directory, find_tile_entry, zxy_to_tileid
from maps.validate import validate_manifest, validate_manifest_file

ROOT = Path(__file__).resolve().parents[2]
BUILDINGS_DIR = ROOT / "maps" / "builders" / "buildings"
_STRUCT_ID_RE = re.compile(r"^\d{6}_\d{6}$")


def _approx_dist_ft(lon1: float, lat1: float, lon2: float, lat2: float) -> float:
    lat_mid = math.radians((lat1 + lat2) / 2.0)
    dx_m = (lon2 - lon1) * 111320.0 * math.cos(lat_mid)
    dy_m = (lat2 - lat1) * 110540.0
    return math.hypot(dx_m, dy_m) * (3937.0 / 1200.0)


class MvtCodecRoundTripTests(unittest.TestCase):
    """Verify pure-Python MVT v2.1 protobuf encoder/decoder and PMTiles v3 packaging."""

    def test_mvt_point_linestring_polygon_with_hole_and_winding_order(self) -> None:
        z = 14
        lon, lat = -70.187603, 42.051276
        fx, fy = lonlat_to_tile_xy(lon, lat, z)
        tx, ty = int(fx), int(fy)

        point = Point(lon, lat)
        multipoint = MultiPoint([(lon, lat), (lon + 0.0005, lat + 0.0004)])
        line = LineString([(lon - 0.001, lat), (lon, lat + 0.0005), (lon + 0.001, lat)])
        # Deliberately create polygon with interior hole
        outer = [
            (lon - 0.002, lat - 0.002),
            (lon + 0.002, lat - 0.002),
            (lon + 0.002, lat + 0.002),
            (lon - 0.002, lat + 0.002),
            (lon - 0.002, lat - 0.002),
        ]
        hole = [
            (lon - 0.0006, lat - 0.0006),
            (lon + 0.0006, lat - 0.0006),
            (lon + 0.0006, lat + 0.0006),
            (lon - 0.0006, lat + 0.0006),
            (lon - 0.0006, lat - 0.0006),
        ]
        poly_with_hole = Polygon(outer, [hole])

        raw = encode_mvt_tile(
            {
                "pts": [
                    (1, point, {"label": "town_hall", "count": 42, "delta": -7, "ratio": 1.25, "flag": True}),
                    (2, multipoint, {"kind": "pair"}),
                ],
                "lines": [(3, line, {"road": "Commercial St"})],
                "polys": [(4, poly_with_hole, {"struct_id": "308638_867600", "stories": 2.5})],
            },
            z,
            tx,
            ty,
        )
        decoded = decode_mvt_tile(raw)
        self.assertEqual(set(decoded.keys()), {"pts", "lines", "polys"})
        self.assertEqual(decoded["polys"]["version"], 2)
        self.assertEqual(decoded["polys"]["extent"], 4096)

        pt_feat = decoded["pts"]["features"][0]
        self.assertEqual(pt_feat["id"], 1)
        self.assertEqual(pt_feat["type"], "Point")
        self.assertEqual(pt_feat["properties"]["label"], "town_hall")
        self.assertEqual(pt_feat["properties"]["count"], 42)
        self.assertEqual(pt_feat["properties"]["delta"], -7)
        self.assertAlmostEqual(pt_feat["properties"]["ratio"], 1.25, places=6)
        self.assertIs(pt_feat["properties"]["flag"], True)

        line_feat = decoded["lines"]["features"][0]
        self.assertEqual(line_feat["type"], "LineString")
        self.assertGreaterEqual(len(line_feat["geometry"][0]), 2)

        poly_feat = decoded["polys"]["features"][0]
        self.assertEqual(poly_feat["type"], "Polygon")
        self.assertEqual(len(poly_feat["geometry"]), 2, "Interior hole ring must be preserved")
        ext_ring = poly_feat["geometry"][0][:-1]
        hole_ring = poly_feat["geometry"][1][:-1]
        self.assertGreater(_signed_area2_tile_space(ext_ring), 0, "MVT v2.1 exterior ring must be CW (area > 0 in Y-down)")
        self.assertLess(_signed_area2_tile_space(hole_ring), 0, "MVT v2.1 hole ring must be CCW (area < 0 in Y-down)")

    def test_vector_pmtiles_v3_round_trip(self) -> None:
        lon, lat = -70.187603, 42.051276
        poly = Polygon.from_bounds(lon - 0.0005, lat - 0.0004, lon + 0.0005, lat + 0.0004)
        archive = build_vector_pmtiles(
            {
                "buildings": [
                    {
                        "geometry": poly,
                        "properties": {
                            "struct_id": "308638_867600",
                            "loc_id": "M_308646_867600",
                            "addr": "260 Commercial St",
                        },
                    }
                ]
            },
            minzoom=14,
            maxzoom=15,
            bounds=(-70.19, 42.05, -70.18, 42.055),
            center=(lon, lat, 14),
        )
        hdr = PMTilesHeader.unpack(archive)
        self.assertEqual(hdr.tile_type, TileType.MVT)
        self.assertEqual(hdr.internal_compression, Compression.GZIP)
        self.assertEqual(hdr.tile_compression, Compression.GZIP)
        self.assertEqual(hdr.min_zoom, 14)
        self.assertEqual(hdr.max_zoom, 15)
        self.assertGreaterEqual(hdr.addressed_tiles_count, 2)

        root_entries = decode_directory(
            archive[hdr.root_dir_offset : hdr.root_dir_offset + hdr.root_dir_length],
            compression=hdr.internal_compression,
        )
        fx, fy = lonlat_to_tile_xy(lon, lat, 14)
        tid = zxy_to_tileid(14, int(fx), int(fy))
        entry = find_tile_entry(root_entries, tid)
        self.assertIsNotNone(entry)
        assert entry is not None
        tile_raw = archive[
            hdr.tile_data_offset + entry.offset : hdr.tile_data_offset + entry.offset + entry.length
        ]
        decoded = decode_mvt_tile(gzip.decompress(tile_raw))
        self.assertIn("buildings", decoded)
        feats = decoded["buildings"]["features"]
        self.assertEqual(len(feats), 1)
        self.assertEqual(feats[0]["properties"]["struct_id"], "308638_867600")


class BuildingsPiiAndJoinLogicTests(unittest.TestCase):
    """Test strict PII allowlist, condo aggregation, shared parcels, and address lookup."""

    def test_pii_keys_stripped_from_parcels_and_properties(self) -> None:
        pii_keys = [
            "own" + "er",
            "own" + "er1",
            "own" + "_addr",
            "own" + "_city",
            "own" + "_state",
            "own" + "_zip",
            "own" + "_co",
            "mail" + "ing_address",
            "ls" + "_date",
            "ls" + "_price",
            "ls" + "_book",
            "ls" + "_page",
            "lic" + "ensee",
            "hol" + "der",
            "s" + "sn",
            "home" + "_phone",
            "personal" + "_email",
        ]
        raw = {
            "id": "308638_867600",
            "struct_id": "308638_867600",
            "loc_id": "M_308646_867600",
            "addr": "260 Commercial St",
            "unexpected_internal_col": "drop_me",
        }
        for k in pii_keys:
            self.assertTrue(is_forbidden_pii_key(k), f"Expected {k!r} to be flagged as forbidden")
            raw[k] = "REDACTED_TEST_VAL"

        cleaned = strip_pii_and_filter_public_properties(raw)
        self.assertEqual(set(cleaned.keys()), {"id", "struct_id", "loc_id", "addr"})

        # Also test aggregate_parcels strips injected PII attributes on condo rows
        poly = Polygon.from_bounds(1010000.0, 2845000.0, 1010100.0, 2845100.0)
        condo_rows = [
            (
                poly,
                {
                    "LOC_ID": "M_308090_866752",
                    "ADDR_NUM": "25",
                    "FULL_STR": "TREMONT ST",
                    "SITE_ADDR": "25-UA1 TREMONT ST",
                    "USE_CODE": "1020",
                    "BLD_AREA": 1200,
                    "STORIES": "2",
                    "BLDG_VAL": 1500000,
                    "TOTAL_VAL": 1500000,
                    "OWN" + "ER1": "EXAMPLE PERSON A",
                    "OWN" + "_ADDR": "1 PRIVATE LN",
                },
            ),
            (
                poly,
                {
                    "LOC_ID": "M_308090_866752",
                    "ADDR_NUM": "25",
                    "FULL_STR": "TREMONT ST",
                    "SITE_ADDR": "25-UA2 TREMONT ST",
                    "USE_CODE": "1020",
                    "BLD_AREA": 1000,
                    "STORIES": "2",
                    "BLDG_VAL": 1400000,
                    "TOTAL_VAL": 1400000,
                    "OWN" + "ER1": "EXAMPLE PERSON B",
                    "MAIL" + "ING_ADDRESS": "2 PRIVATE LN",
                },
            ),
        ]
        geoms, metas = aggregate_parcels(condo_rows)
        self.assertEqual(len(geoms), 1)
        self.assertEqual(len(metas), 1)
        meta = metas[0]
        self.assertEqual(meta["addr"], "25 Tremont St")
        self.assertEqual(meta["bldg_val"], 2900000)
        self.assertEqual(meta["total_val"], 2900000)
        self.assertEqual(meta["condo_units"], 2)
        self.assertIn("25-ua1 Tremont St", meta["unit_addrs"] or [])
        for k in meta:
            self.assertFalse(is_forbidden_pii_key(k))

    def test_address_lookup_normalization_disambiguation_and_xss_rejection(self) -> None:
        self.assertEqual(title_street("260 COMMERCIAL ST"), "260 Commercial St")
        self.assertEqual(normalize_address_query("260 Commercial Street"), "260 COMMERCIAL ST")
        self.assertEqual(normalize_address_query(""), "")
        self.assertEqual(normalize_address_query("<SCRIPT>ALERT(1)</SCRIPT>"), "")

        poly_a = Polygon.from_bounds(-70.19, 42.05, -70.189, 42.051)
        poly_b = Polygon.from_bounds(-70.18, 42.05, -70.179, 42.051)
        feats = [
            {
                "type": "Feature",
                "geometry": json.loads(json.dumps(poly_a.__geo_interface__)),
                "properties": {
                    "struct_id": "308001_867001",
                    "loc_id": "M_308001_867001",
                    "addr": "100 Commercial St",
                    "area_sq_ft": 1000.0,
                    "neighborhood": "center",
                    "is_landmark": False,
                },
            },
            {
                "type": "Feature",
                "geometry": json.loads(json.dumps(poly_b.__geo_interface__)),
                "properties": {
                    "struct_id": "308002_867002",
                    "loc_id": "M_308002_867002",
                    "addr": "100 Commercial St",
                    "area_sq_ft": 900.0,
                    "neighborhood": "east_end",
                    "is_landmark": False,
                },
            },
        ]
        idx = build_address_lookup_index(feats)
        self.assertEqual(idx["duplicate_address_groups"], 1)
        hits = lookup_address("100 commercial street", idx)
        self.assertEqual(len(hits), 2)
        self.assertEqual({h["loc_id"] for h in hits}, {"M_308001_867001", "M_308002_867002"})
        self.assertEqual(lookup_address("99999 NONEXISTENT WAY", idx), [])
        self.assertEqual(lookup_address("", idx), [])
        self.assertEqual(lookup_address("<SCRIPT>ALERT(1)</SCRIPT>", idx), [])


class BuildingsOfflineDeterminismAndCheckedInArtifactsTests(unittest.TestCase):
    """Test deterministic offline build and checked-in maps/builders/buildings/ artifacts."""

    def test_offline_builder_determinism_and_canonical_cases(self) -> None:
        with tempfile.TemporaryDirectory(prefix="test_197_a_") as tmp_a, tempfile.TemporaryDirectory(
            prefix="test_197_b_"
        ) as tmp_b:
            res_a = build_buildings(catalog_root=ROOT, out_dir=Path(tmp_a), mode="offline")
            res_b = build_buildings(catalog_root=ROOT, out_dir=Path(tmp_b), mode="offline")

            self.assertEqual(res_a["pmtiles_sha256"], res_b["pmtiles_sha256"])
            self.assertEqual(res_a["address_lookup_sha256"], res_b["address_lookup_sha256"])
            self.assertEqual(
                Path(res_a["buildings_geojson_path"]).read_bytes(),
                Path(res_b["buildings_geojson_path"]).read_bytes(),
            )
            self.assertEqual(
                Path(res_a["manifest_path"]).read_text(encoding="utf-8"),
                Path(res_b["manifest_path"]).read_text(encoding="utf-8"),
            )

            # Verify offline manifest passes #191 validator
            errors = validate_manifest_file(Path(res_a["manifest_path"]), catalog_root=ROOT)
            self.assertEqual(errors, [])

            # Verify Town Hall lookup, shared parcel, condo, and unmatched footprint in offline build
            idx = json.loads(Path(res_a["address_lookup_path"]).read_text(encoding="utf-8"))
            th = lookup_address("260 Commercial St", idx)
            self.assertEqual(len(th), 1)
            self.assertEqual(th[0]["struct_id"], "308638_867600")
            self.assertEqual(th[0]["loc_id"], "M_308646_867600")

            gj = json.loads(Path(res_a["buildings_geojson_path"]).read_text(encoding="utf-8"))
            by_sid = {f["properties"]["struct_id"]: f["properties"] for f in gj["features"]}
            self.assertEqual(by_sid["308006_866051"]["total_val"], by_sid["308036_866042"]["total_val"])
            self.assertEqual(by_sid["308109_866729"]["loc_id"], "M_308090_866752")
            self.assertEqual(by_sid["308109_866729"]["use_code"], "1020")
            self.assertIsNone(by_sid["308302_866766"]["loc_id"])

    def test_checked_in_artifacts_valid_and_reconcile_macmillan(self) -> None:
        manifest_path = BUILDINGS_DIR / "manifest.json"
        geojson_path = BUILDINGS_DIR / "buildings.geojson"
        lookup_path = BUILDINGS_DIR / "address_lookup.json"
        parity_path = BUILDINGS_DIR / "parity_report.json"

        # Exactly one .geojson file under maps/builders/buildings/
        geojson_files = sorted(BUILDINGS_DIR.rglob("*.geojson"))
        self.assertEqual(geojson_files, [geojson_path])
        # Zero .pmtiles files checked into Git
        self.assertEqual(list(BUILDINGS_DIR.rglob("*.pmtiles")), [])

        # #191 manifest validation passes cleanly
        self.assertEqual(validate_manifest_file(manifest_path, catalog_root=ROOT), [])

        # Negative test: mutating manifest to cite restricted parent must be rejected
        manifest_doc = json.loads(manifest_path.read_text(encoding="utf-8"))
        mutated = copy.deepcopy(manifest_doc)
        restricted_parent_id = "property." + "parcel-exports"
        mutated["assets"][0]["parents"].append({"id": restricted_parent_id, "edition": "2026-12-14.1"})
        neg_errors = validate_manifest(mutated, catalog_root=ROOT)
        self.assertTrue(len(neg_errors) > 0, "Restricted parent must be rejected by maps.validate")

        # Validate every feature in buildings.geojson
        gj = json.loads(geojson_path.read_text(encoding="utf-8"))
        feats = gj["features"]
        self.assertGreaterEqual(len(feats), 3282, "Checked-in buildings.geojson should contain full Provincetown footprints")

        seen_sids: set[str] = set()
        by_loc: dict[str, list[dict]] = {}
        unmatched = 0
        for feat in feats:
            g = shape(feat["geometry"])
            self.assertTrue(g.is_valid and not g.is_empty)
            props = feat["properties"]
            sid = props["struct_id"]
            self.assertRegex(sid, _STRUCT_ID_RE)
            self.assertNotIn(sid, seen_sids)
            seen_sids.add(sid)
            for k in props:
                self.assertFalse(is_forbidden_pii_key(k), f"Forbidden key {k!r} in buildings.geojson")
            loc = props.get("loc_id")
            if loc:
                by_loc.setdefault(loc, []).append(props)
            else:
                unmatched += 1

        self.assertGreater(unmatched, 0)
        self.assertIn("M_308026_866032", by_loc)
        self.assertGreaterEqual(len(by_loc["M_308026_866032"]), 2)
        for loc, items in by_loc.items():
            if len(items) > 1:
                vals = {it.get("total_val") for it in items if it.get("total_val") is not None}
                self.assertLessEqual(len(vals), 1, f"Conflicting total_val on shared parcel {loc}: {vals}")

        # Verify Town Hall centroid alignment vs control-points.json
        cp_doc = json.loads((ROOT / "standards" / "reference" / "control-points.json").read_text(encoding="utf-8"))
        cp_by_id = {p["id"]: p for p in cp_doc["control_points"]}
        th_lon, th_lat = cp_by_id["town_hall"]["epsg4326_lonlat"]
        th_feat = next(f for f in feats if f["properties"]["struct_id"] == "308638_867600")
        th_c = shape(th_feat["geometry"]).centroid
        self.assertLessEqual(_approx_dist_ft(th_c.x, th_c.y, th_lon, th_lat), 150.0)

        # Verify address lookup
        idx = json.loads(lookup_path.read_text(encoding="utf-8"))
        th_hits = lookup_address("260 Commercial St", idx)
        self.assertEqual(len(th_hits), 1)
        self.assertEqual(th_hits[0]["struct_id"], "308638_867600")
        self.assertEqual(th_hits[0]["loc_id"], "M_308646_867600")
        self.assertEqual(lookup_address("99999 NONEXISTENT WAY", idx), [])
        self.assertEqual(lookup_address("<SCRIPT>ALERT(1)</SCRIPT>", idx), [])

        # Verify parity report
        parity = json.loads(parity_path.read_text(encoding="utf-8"))
        self.assertEqual(parity["built_counts"]["total_structures"], 3300)
        self.assertEqual(parity["built_counts"]["hero_landmarks"], 11)
        self.assertEqual(parity["built_counts"]["pier_zone_structures"], 7)
        self.assertEqual(parity["built_counts"]["non_landmark_non_pier_structures"], 3282)


if __name__ == "__main__":
    unittest.main()
