"""Unit and integration tests for #201 Navigation Aids, Marine Features, Eelgrass, and Shorelines."""

from __future__ import annotations

import copy
import gzip
import json
import tempfile
import unittest
from pathlib import Path

from shapely.geometry import shape

from maps.builders.buildings.mvt import decode_mvt_tile, lonlat_to_tile_xy
from maps.builders.marine import (
    EELGRASS_BASELINE_ACRES,
    EXPECTED_NAV_AID_COUNT,
    REQUIRED_SHORELINE_EPOCHS,
    build_marine,
    filter_historical_shorelines,
    filter_operational_nav_aids,
    is_excluded_marine_feature,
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
MARINE_DIR = ROOT / "maps" / "builders" / "marine"
PTOWN_EXTENDED = (-70.35, 41.95, -70.05, 42.15)


class MarineFilteringAndExclusionTests(unittest.TestCase):
    """Verify moorings, synthetic/simulated aids, and restricted CCS references are stripped."""

    def test_moorings_and_synthetic_or_simulated_aids_rejected(self) -> None:
        injected_bad = [
            {
                "type": "Feature",
                "id": "mooring_101",
                "properties": {"id": "mooring_101", "kind": "mooring", "name": "West End Mooring 101"},
                "geometry": {"type": "Point", "coordinates": [-70.19, 42.04]},
            },
            {
                "type": "Feature",
                "id": "sim_buoy_1",
                "properties": {"id": "sim_buoy_1", "kind": "buoy_green", "synthetic": True},
                "geometry": {"type": "Point", "coordinates": [-70.18, 42.04]},
            },
            {
                "type": "Feature",
                "id": "sim_buoy_2",
                "properties": {"id": "sim_buoy_2", "kind": "buoy_red", "simulated": True},
                "geometry": {"type": "Point", "coordinates": [-70.18, 42.04]},
            },
            {
                "type": "Feature",
                "id": "sim_buoy_3",
                "properties": {"id": "sim_buoy_3", "kind": "beacon", "data_kind": "simulation"},
                "geometry": {"type": "Point", "coordinates": [-70.18, 42.04]},
            },
            {
                "type": "Feature",
                "id": "ccs_bad",
                "properties": {
                    "id": "ccs_bad",
                    "kind": "eelgrass",
                    "source": "coast.eelgrass" + "-survey",
                },
                "geometry": {"type": "Point", "coordinates": [-70.18, 42.04]},
            },
        ]
        valid_aid = {
            "type": "Feature",
            "id": "long_point_light",
            "properties": {
                "id": "long_point_light",
                "name": "Long Point Light",
                "kind": "lighthouse",
                "characteristic": "Fl G 4s",
                "color": "green",
                "uscg_ll_nr": "13140",
            },
            "geometry": {"type": "Point", "coordinates": [-70.1686358, 42.0331315]},
        }
        for bad in injected_bad:
            self.assertTrue(is_excluded_marine_feature(bad), f"Expected exclusion for {bad['id']}")
        self.assertFalse(is_excluded_marine_feature(valid_aid))

        kept = filter_operational_nav_aids([*injected_bad, valid_aid])
        self.assertEqual(len(kept), 1)
        self.assertEqual(kept[0]["properties"]["id"], "long_point_light")
        self.assertIs(kept[0]["properties"]["synthetic"], False)

    def test_historical_shoreline_filter_requires_year_and_datum_indicator(self) -> None:
        bad_missing_datum = {
            "type": "Feature",
            "properties": {"survey_year": 1933, "planning_only": True},
            "geometry": {"type": "LineString", "coordinates": [[-70.174, 42.026], [-70.173, 42.027]]},
        }
        good = {
            "type": "Feature",
            "properties": {
                "survey_year": 2018,
                "segment_index": 0,
                "datum_indicator": "Lidar-derived Mean High Water (MHW) shoreline",
                "planning_only": True,
            },
            "geometry": {"type": "LineString", "coordinates": [[-70.174, 42.026], [-70.173, 42.027]]},
        }
        kept = filter_historical_shorelines([bad_missing_datum, good])
        self.assertEqual(len(kept), 1)
        self.assertEqual(kept[0]["properties"]["survey_year"], 2018)
        self.assertIs(kept[0]["properties"]["planning_only"], True)


class MarineCheckedInAndBuilderTests(unittest.TestCase):
    """Verify checked-in #201 artifacts, offline PMTiles build, MVT decode, and #191 validation."""

    def test_checked_in_manifest_validates_and_rejects_restricted_ccs_parent(self) -> None:
        manifest_path = MARINE_DIR / "manifest.json"
        errors = validate_manifest_file(manifest_path, catalog_root=ROOT)
        self.assertEqual(errors, [], f"marine manifest failed validation: {errors}")

        mf = json.loads(manifest_path.read_text(encoding="utf-8"))
        asset = mf["assets"][0]
        self.assertEqual(asset["id"], "marine.local-features")
        self.assertEqual(asset["minzoom"], 10)
        self.assertEqual(asset["maxzoom"], 16)
        self.assertIn("not for navigation", asset["rights"]["display_warning"].lower())
        full_low = json.dumps(mf).lower()
        self.assertIn("historical", full_low)
        self.assertIn("planning", full_low)

        parent_ids = {p["id"] for p in asset["parents"]}
        self.assertEqual(parent_ids, {"marine.navigation", "coast.eelgrass-state", "coast.shoreline"})

        # Restricted CCS eelgrass and excluded mooring parents MUST be rejected by #191 validator
        for bad_parent, bad_ed in (
            ("coast.eelgrass" + "-survey", "2026-12-14.1"),
            ("harbor.mooring" + "-evidence", "2026-12-14.0"),
        ):
            mutated = copy.deepcopy(mf)
            mutated["assets"][0]["parents"].append({"id": bad_parent, "edition": bad_ed})
            mut_errors = validate_manifest(mutated, catalog_root=ROOT)
            self.assertTrue(mut_errors, f"Expected restricted/excluded parent {bad_parent}@{bad_ed} to be rejected")

    def test_checked_in_geojsons_and_zero_forbidden_substrings(self) -> None:
        forbidden = (
            "harbor.mooring" + "-evidence",
            "harbor.field" + "-design",
            "coast.eelgrass" + "-survey",
        )
        for path in sorted(MARINE_DIR.glob("*.json")) + sorted(MARINE_DIR.glob("*.geojson")):
            raw = path.read_text(encoding="utf-8")
            for tok in forbidden:
                self.assertNotIn(tok, raw, f"Forbidden token {tok!r} leaked into {path.name}")

        # 1. Exactly 10 USCG nav aids with 13140, 13135, long_point_light, zero moorings/synthetic
        nav_fc = json.loads((MARINE_DIR / "nav_aids.geojson").read_text(encoding="utf-8"))
        nav_feats = nav_fc["features"]
        self.assertEqual(len(nav_feats), EXPECTED_NAV_AID_COUNT)
        nav_ids = {f["properties"]["id"] for f in nav_feats}
        ll_nrs = {f["properties"]["uscg_ll_nr"] for f in nav_feats}
        self.assertIn("long_point_light", nav_ids)
        self.assertIn("13140", ll_nrs)
        self.assertIn("13135", ll_nrs)
        for f in nav_feats:
            props = f["properties"]
            self.assertNotIn("mooring", str(props.get("kind", "")).lower())
            self.assertIsNot(props.get("synthetic"), True)
            self.assertIsNot(props.get("simulated"), True)
            g = shape(f["geometry"])
            self.assertTrue(g.is_valid and not g.is_empty)

        # 2. MassDEP eelgrass valid closed polygons summing to 592.85 +/- 15.0 ac
        eel_fc = json.loads((MARINE_DIR / "eelgrass.geojson").read_text(encoding="utf-8"))
        eel_feats = eel_fc["features"]
        self.assertGreater(len(eel_feats), 0)
        total_acres = 0.0
        for f in eel_feats:
            geom_dict = f["geometry"]
            self.assertIn(geom_dict["type"], ("Polygon", "MultiPolygon"))
            rings = (
                geom_dict["coordinates"]
                if geom_dict["type"] == "Polygon"
                else [r for p in geom_dict["coordinates"] for r in p]
            )
            for ring in rings:
                self.assertGreaterEqual(len(ring), 4)
                self.assertEqual(ring[0], ring[-1])
            g = shape(geom_dict)
            self.assertTrue(g.is_valid and not g.is_empty)
            w, s, e, n = g.bounds
            self.assertGreaterEqual(w, PTOWN_EXTENDED[0])
            self.assertLessEqual(e, PTOWN_EXTENDED[2])
            self.assertGreaterEqual(s, PTOWN_EXTENDED[1])
            self.assertLessEqual(n, PTOWN_EXTENDED[3])
            total_acres += float(f["properties"]["acres"])
        self.assertAlmostEqual(total_acres, EELGRASS_BASELINE_ACRES, delta=15.0)
        self.assertAlmostEqual(float(eel_fc["total_acres"]), total_acres, places=2)

        # 3. Historical shorelines preserve exact {1933, 1994, 2018} epochs with datum_indicator & planning_only: true
        shore_fc = json.loads((MARINE_DIR / "historical_shorelines.geojson").read_text(encoding="utf-8"))
        shore_feats = shore_fc["features"]
        self.assertEqual(len(shore_feats), 11)
        epochs: set[int] = set()
        for f in shore_feats:
            props = f["properties"]
            epochs.add(int(props["survey_year"]))
            self.assertTrue(props.get("datum_indicator"))
            self.assertIs(props.get("planning_only"), True)
            g = shape(f["geometry"])
            self.assertTrue(g.is_valid and not g.is_empty)
        self.assertEqual(epochs, REQUIRED_SHORELINE_EPOCHS)

    def test_offline_builder_pmtiles_v3_and_mvt_round_trip(self) -> None:
        with tempfile.TemporaryDirectory(prefix="ptown_marine_test_") as tmp:
            res = build_marine(mode="offline", out_dir=Path(tmp), catalog_root=ROOT)
            self.assertEqual(res["nav_aid_count"], 10)
            self.assertEqual(res["eelgrass_count"], 4)
            self.assertAlmostEqual(res["eelgrass_total_acres"], EELGRASS_BASELINE_ACRES, delta=15.0)
            self.assertEqual(res["shoreline_epochs"], [1933, 1994, 2018])

            checked_manifest = json.loads((MARINE_DIR / "manifest.json").read_text(encoding="utf-8"))
            self.assertEqual(res["pmtiles_sha256"], checked_manifest["assets"][0]["sha256"])
            self.assertEqual(res["pmtiles_size_bytes"], checked_manifest["assets"][0]["size_bytes"])

            archive = Path(res["pmtiles_path"]).read_bytes()
            hdr = PMTilesHeader.unpack(archive)
            self.assertEqual(hdr.tile_type, TileType.MVT)
            self.assertEqual(hdr.internal_compression, Compression.GZIP)
            self.assertEqual(hdr.tile_compression, Compression.GZIP)
            self.assertEqual(hdr.min_zoom, 10)
            self.assertEqual(hdr.max_zoom, 16)

            root_entries = decode_directory(
                archive[hdr.root_dir_offset : hdr.root_dir_offset + hdr.root_dir_length],
                compression=hdr.internal_compression,
            )

            # Decode z12 tile covering Long Point & Provincetown Harbor — must have all 3 layers!
            fx, fy = lonlat_to_tile_xy(-70.1686358, 42.0331315, 12)
            entry = find_tile_entry(root_entries, zxy_to_tileid(12, int(fx), int(fy)))
            self.assertIsNotNone(entry)
            assert entry is not None
            raw_tile = archive[
                hdr.tile_data_offset + entry.offset : hdr.tile_data_offset + entry.offset + entry.length
            ]
            layers = decode_mvt_tile(gzip.decompress(raw_tile))
            self.assertIn("nav_aids", layers)
            self.assertIn("eelgrass", layers)
            self.assertIn("historical_shorelines", layers)
            self.assertTrue(
                any(f["properties"].get("uscg_ll_nr") == "13140" for f in layers["nav_aids"]["features"]),
                "Expected Long Point Light (13140) in z12 harbor tile",
            )
            shore_years = {f["properties"].get("survey_year") for f in layers["historical_shorelines"]["features"]}
            self.assertEqual(shore_years, {1933, 1994, 2018})


if __name__ == "__main__":
    unittest.main()
