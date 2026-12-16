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

from shapely.geometry import GeometryCollection, LineString, MultiPoint, Point, Polygon, shape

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

    def test_mvt_rejects_out_of_range_64bit_ints_and_feat_ids(self) -> None:
        z = 14
        lon, lat = -70.187603, 42.051276
        fx, fy = lonlat_to_tile_xy(lon, lat, z)
        tx, ty = int(fx), int(fy)
        pt = Point(lon, lat)

        # Exact 64-bit bounds must round-trip cleanly
        raw_ok = encode_mvt_tile(
            {
                "bounds": [
                    (
                        (1 << 64) - 1,
                        pt,
                        {
                            "u64_max": (1 << 64) - 1,
                            "s64_min": -(1 << 63),
                            "s64_max": (1 << 63) - 1,
                            "zero": 0,
                        },
                    )
                ]
            },
            z,
            tx,
            ty,
        )
        decoded = decode_mvt_tile(raw_ok)
        feat = decoded["bounds"]["features"][0]
        self.assertEqual(feat["id"], (1 << 64) - 1)
        self.assertEqual(feat["properties"]["u64_max"], (1 << 64) - 1)
        self.assertEqual(feat["properties"]["s64_min"], -(1 << 63))
        self.assertEqual(feat["properties"]["s64_max"], (1 << 63) - 1)

        # Out-of-range property values must raise OverflowError
        for bad_val in (1 << 64, 1 << 70, -(1 << 63) - 1, -(1 << 70)):
            with self.assertRaises(OverflowError):
                encode_mvt_tile({"bad": [(1, pt, {"v": bad_val})]}, z, tx, ty)

        # Out-of-range feat_id must raise OverflowError; bool/non-int must raise TypeError
        for bad_id in (-1, 1 << 64, 1 << 70):
            with self.assertRaises(OverflowError):
                encode_mvt_tile({"bad": [(bad_id, pt, {"ok": 1})]}, z, tx, ty)
        with self.assertRaises(TypeError):
            encode_mvt_tile({"bad": [(True, pt, {"ok": 1})]}, z, tx, ty)  # type: ignore[arg-type]

        # build_vector_pmtiles honors integer 'id' per docstring and rejects > UINT64_MAX
        archive = build_vector_pmtiles(
            {"pts": [{"id": 9876543210, "geometry": pt, "properties": {"label": "int_id"}}]},
            minzoom=14,
            maxzoom=14,
            bounds=(-70.19, 42.05, -70.18, 42.055),
            center=(lon, lat, 14),
        )
        hdr = PMTilesHeader.unpack(archive)
        entries = decode_directory(
            archive[hdr.root_dir_offset : hdr.root_dir_offset + hdr.root_dir_length],
            compression=hdr.internal_compression,
        )
        entry = find_tile_entry(entries, zxy_to_tileid(14, tx, ty))
        self.assertIsNotNone(entry)
        assert entry is not None
        tile_raw = archive[hdr.tile_data_offset + entry.offset : hdr.tile_data_offset + entry.offset + entry.length]
        dec_pts = decode_mvt_tile(gzip.decompress(tile_raw))
        self.assertEqual(dec_pts["pts"]["features"][0]["id"], 9876543210)

        with self.assertRaises(OverflowError):
            build_vector_pmtiles(
                {"pts": [{"id": 1 << 64, "geometry": pt, "properties": {"label": "too_big"}}]},
                minzoom=14,
                maxzoom=14,
                bounds=(-70.19, 42.05, -70.18, 42.055),
                center=(lon, lat, 14),
            )

    def test_mvt_preserves_geometry_dimension_family_without_silent_downgrade(self) -> None:
        z = 14
        lon, lat = -70.187603, 42.051276
        fx, fy = lonlat_to_tile_xy(lon, lat, z)
        tx, ty = int(fx), int(fy)

        # Degenerate collinear polygon collapses to MultiLineString under make_valid();
        # MUST NOT be downgraded to LineString in encode_mvt_tile or build_vector_pmtiles.
        collinear_poly = Polygon(
            [
                (lon, lat),
                (lon + 0.002, lat),
                (lon + 0.001, lat),
                (lon, lat),
            ]
        )
        raw_collinear = encode_mvt_tile({"polys": [(1, collinear_poly, {"kind": "degenerate"})]}, z, tx, ty)
        self.assertEqual(raw_collinear, b"")

        valid_poly = Polygon.from_bounds(lon - 0.0005, lat - 0.0004, lon + 0.0005, lat + 0.0004)
        archive = build_vector_pmtiles(
            {
                "polys": [
                    {"geometry": collinear_poly, "properties": {"kind": "degenerate"}},
                    {"geometry": valid_poly, "properties": {"kind": "valid"}},
                ]
            },
            minzoom=14,
            maxzoom=14,
            bounds=(-70.19, 42.05, -70.18, 42.055),
            center=(lon, lat, 14),
        )
        hdr = PMTilesHeader.unpack(archive)
        entries = decode_directory(
            archive[hdr.root_dir_offset : hdr.root_dir_offset + hdr.root_dir_length],
            compression=hdr.internal_compression,
        )
        entry = find_tile_entry(entries, zxy_to_tileid(14, tx, ty))
        self.assertIsNotNone(entry)
        assert entry is not None
        tile_raw = archive[hdr.tile_data_offset + entry.offset : hdr.tile_data_offset + entry.offset + entry.length]
        dec = decode_mvt_tile(gzip.decompress(tile_raw))
        feats = dec["polys"]["features"]
        self.assertEqual(len(feats), 1)
        self.assertEqual(feats[0]["type"], "Polygon")
        self.assertEqual(feats[0]["properties"]["kind"], "valid")

        # LineString grazing only a single corner of the tile clip box collapses to a Point;
        # MUST NOT be downgraded to Point.
        from maps.builders.buildings.mvt import DEFAULT_BUFFER, DEFAULT_EXTENT, tile_bounds_wgs84

        west, south, east, north = tile_bounds_wgs84(z, tx, ty)
        buf_lon = (east - west) * (DEFAULT_BUFFER / float(DEFAULT_EXTENT))
        buf_lat = (north - south) * (DEFAULT_BUFFER / float(DEFAULT_EXTENT))
        clip_e = east + buf_lon
        clip_n = north + buf_lat
        corner_line = LineString([(clip_e - 0.001, clip_n + 0.001), (clip_e + 0.001, clip_n - 0.001)])
        raw_corner = encode_mvt_tile({"lines": [(1, corner_line, {"kind": "grazing"})]}, z, tx, ty)
        self.assertEqual(raw_corner, b"")

        # GeometryCollection retains highest-dimension fallback (Polygon > LineString > Point)
        gc = GeometryCollection([Point(lon, lat), valid_poly])
        raw_gc = encode_mvt_tile({"mixed": [(7, gc, {"kind": "gc"})]}, z, tx, ty)
        dec_gc = decode_mvt_tile(raw_gc)
        self.assertEqual(dec_gc["mixed"]["features"][0]["type"], "Polygon")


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
        self.assertIn("25-UA1 Tremont St", meta["unit_addrs"] or [])
        for k in meta:
            self.assertFalse(is_forbidden_pii_key(k))

        # Single-row condo parcel (USE_CODE=1020) keeps clean base addr and retains unit alias
        single_condo = [
            (
                poly,
                {
                    "LOC_ID": "M_307982_866404",
                    "ADDR_NUM": "24",
                    "FULL_STR": "POINT ST",
                    "SITE_ADDR": "24-U5 POINT ST",
                    "USE_CODE": "1020",
                    "BLDG_VAL": 500000,
                    "TOTAL_VAL": 500000,
                },
            )
        ]
        _, single_metas = aggregate_parcels(single_condo)
        self.assertEqual(single_metas[0]["addr"], "24 Point St")
        self.assertEqual(single_metas[0]["unit_addrs"], ["24-U5 Point St"])

        # Sentinel string scrubbing ('null', 'none', 'undefined', 'nan')
        scrubbed = strip_pii_and_filter_public_properties(
            {"id": "1", "addr": "null", "style": "None", "zoning": "undefined", "use_desc": "NaN"}
        )
        self.assertIsNone(scrubbed["addr"])
        self.assertIsNone(scrubbed["style"])
        self.assertIsNone(scrubbed["zoning"])
        self.assertIsNone(scrubbed["use_desc"])

    def test_address_lookup_normalization_disambiguation_and_xss_rejection(self) -> None:
        self.assertEqual(title_street("260 COMMERCIAL ST"), "260 Commercial St")
        self.assertEqual(title_street("25-UA1 TREMONT ST"), "25-UA1 Tremont St")
        self.assertEqual(title_street("23-ua-1 winthrop st"), "23-UA-1 Winthrop St")
        self.assertEqual(normalize_address_query("260 Commercial Street"), "260 COMMERCIAL ST")
        self.assertEqual(normalize_address_query("15 Mechanic St Unit 1"), "15 MECHANIC ST UNIT 1")
        self.assertEqual(normalize_address_query("15 Mechanic Street Unit 1"), "15 MECHANIC ST UNIT 1")
        self.assertEqual(normalize_address_query("15 Mechanic St #1"), "15 MECHANIC ST UNIT 1")
        self.assertEqual(normalize_address_query("160 Bradford St Ext Unit 1"), "160 BRADFORD ST EXT UNIT 1")
        self.assertEqual(
            normalize_address_query("160 Bradford Street Extension Unit 1"),
            "160 BRADFORD ST EXT UNIT 1",
        )
        self.assertEqual(normalize_address_query("19 Ryder St Ext"), "19 RYDER ST EXT")
        self.assertEqual(normalize_address_query("19 Ryder Street Extension"), "19 RYDER ST EXT")
        self.assertEqual(normalize_address_query("7 Lovetts Ct Unit 9"), "7 LOVETTS CT UNIT 9")
        self.assertEqual(normalize_address_query("7 Lovetts Court Unit 9"), "7 LOVETTS CT UNIT 9")
        self.assertEqual(normalize_address_query("53 Harry Kemp Wy Unit 1"), "53 HARRY KEMP WAY UNIT 1")
        self.assertEqual(normalize_address_query("53 Harry Kemp Way Unit 1"), "53 HARRY KEMP WAY UNIT 1")
        self.assertEqual(normalize_address_query("14 Court Street"), "14 COURT ST")
        self.assertEqual(normalize_address_query("14 Ships Way Road"), "14 SHIPS WAY RD")
        self.assertEqual(normalize_address_query("15 Mechanic Street Apartment 2"), "15 MECHANIC ST APT 2")
        self.assertEqual(normalize_address_query("15 Mechanic Street Suite 3"), "15 MECHANIC ST STE 3")
        self.assertEqual(normalize_address_query("15 Mechanic Street Building B"), "15 MECHANIC ST BLDG B")
        self.assertEqual(normalize_address_query("15 Mechanic Street Floor 2"), "15 MECHANIC ST FL 2")
        self.assertEqual(normalize_address_query("15 Mechanic Street Lot 4"), "15 MECHANIC ST LOT 4")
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

        # Verify manifest vertical_datum metadata and rights.fields completeness
        bldg_asset = manifest_doc["assets"][0]
        self.assertIs(bldg_asset["contains_elevation_or_depth"], True)
        self.assertEqual(bldg_asset["vertical_datum"]["datum"], "NAVD88")
        self.assertEqual(bldg_asset["vertical_datum"]["epoch"], "1988")
        self.assertEqual(bldg_asset["vertical_datum"]["units"], "ft")
        self.assertEqual(bldg_asset["vertical_datum"]["positive"], "up")

        emitted_bldg_keys = {k for f in feats for k in f["properties"]}
        self.assertEqual(emitted_bldg_keys, set(bldg_asset["rights"]["fields"]))

        # Negative test: stripping vertical_datum while contains_elevation_or_depth=True fails maps.validate
        no_vd = copy.deepcopy(manifest_doc)
        del no_vd["assets"][0]["vertical_datum"]
        self.assertTrue(len(validate_manifest(no_vd, catalog_root=ROOT)) > 0)

        # Verify address lookup & B1 unit-level suffix parity across all checked-in UNIT entries
        idx = json.loads(lookup_path.read_text(encoding="utf-8"))
        addr_asset = manifest_doc["assets"][1]
        emitted_addr_keys = {k for e in idx["entries"] for k in e}
        self.assertEqual(emitted_addr_keys, set(addr_asset["rights"]["fields"]))

        th_hits = lookup_address("260 Commercial St", idx)
        self.assertEqual(len(th_hits), 1)
        self.assertEqual(th_hits[0]["struct_id"], "308638_867600")
        self.assertEqual(th_hits[0]["loc_id"], "M_308646_867600")
        self.assertEqual(lookup_address("99999 NONEXISTENT WAY", idx), [])
        self.assertEqual(lookup_address("<SCRIPT>ALERT(1)</SCRIPT>", idx), [])

        mech_abbr = lookup_address("15 Mechanic St Unit 1", idx)
        mech_full = lookup_address("15 Mechanic Street Unit 1", idx)
        mech_hash = lookup_address("15 Mechanic St #1", idx)
        self.assertEqual(len(mech_abbr), 1)
        self.assertEqual(mech_abbr, mech_full)
        self.assertEqual(mech_abbr, mech_hash)

        brad_abbr = lookup_address("160 Bradford St Ext Unit 1", idx)
        brad_full = lookup_address("160 Bradford Street Extension Unit 1", idx)
        self.assertEqual(len(brad_abbr), 1)
        self.assertEqual(brad_abbr, brad_full)

        unit_entries = [e for e in idx["entries"] if " UNIT " in e["normalized_addr"]]
        self.assertGreaterEqual(len(unit_entries), 88)
        for entry in unit_entries:
            addr_val = entry["addr"]
            norm_val = entry["normalized_addr"]
            hash_q = re.sub(r"\bUnit\s+", "#", addr_val, flags=re.IGNORECASE)
            self.assertTrue(
                len(lookup_address(addr_val, idx)) >= 1,
                f"Unit address failed self-lookup: {addr_val!r}",
            )
            self.assertTrue(
                len(lookup_address(norm_val, idx)) >= 1,
                f"Unit normalized key failed lookup: {norm_val!r}",
            )
            self.assertEqual(
                lookup_address(hash_q, idx),
                lookup_address(addr_val, idx),
                f"Unit # query mismatch for {addr_val!r}",
            )

        # Verify parity report matches GeoJSON count
        parity = json.loads(parity_path.read_text(encoding="utf-8"))
        self.assertEqual(len(feats), parity["built_counts"]["total_structures"])
        self.assertEqual(parity["built_counts"]["total_structures"], 3300)
        self.assertEqual(parity["built_counts"]["hero_landmarks"], 11)
        self.assertEqual(parity["built_counts"]["pier_zone_structures"], 7)
        self.assertEqual(parity["built_counts"]["non_landmark_non_pier_structures"], 3282)
        self.assertIs(parity["canonical_fixtures_verified"]["condo_M_308090_866752_present"], True)


if __name__ == "__main__":
    unittest.main()
