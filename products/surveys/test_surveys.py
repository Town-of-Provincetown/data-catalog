import json
import math
import tempfile
import unittest
from pathlib import Path

from scripts.catalog.checks import geospatial, integrity, publication
from scripts.catalog.data import ROOT, Catalog, load

DEPTH_NODATA_THRESH = -100000.0
M_TO_FT = 3.28084


def probe_depth_cell(cell, caller_tenant, viewer_role="public", admin_action=False):
    """Mirror PierKeeper tenant RLS, admin gate, datum offset, nodata, and display units."""
    if admin_action and viewer_role != "admin":
        raise PermissionError("RequireAdmin denied non-admin viewer")
    if cell["tenant_key"] != caller_tenant:
        return None
    if cell["source_srid"] in (0, 4326):
        raise ValueError("ErrBadSurvey: projected metric SRID required")
    elev_m = cell["elev_m"]
    if elev_m <= DEPTH_NODATA_THRESH:
        return None
    depth_m = round(cell["low_water_offset_m"] - elev_m, 4)
    return {
        "depth_m": depth_m,
        "depth_ft": round(depth_m * M_TO_FT, 2),
        "is_drying": depth_m <= 0,
    }


class SurveysCatalogTests(unittest.TestCase):
    def setUp(self):
        self.contract = load(ROOT / "products/surveys/records/survey.layer-contract/2026-12-14.1.json")
        self.tile = load(ROOT / "products/surveys/records/survey.depth-tile/2026-12-14.1.json")
        self.contract_rows = load(ROOT / "products/surveys/data/survey-layer-contract.json")
        self.probe_fc = load(ROOT / "products/surveys/data/synthetic-depth-probe.geojson")
        self.deps = load(ROOT / "inventory/surveys/dependencies.json")

    def test_synthetic_sounding_raster_cells_datum_units_and_nodata(self):
        cells = {f["properties"]["cell_id"]: f["properties"] for f in self.probe_fc["features"]}

        # Known submerged raster cell
        submerged = probe_depth_cell(cells["syn-submerged-01"], caller_tenant="tenant-alpha")
        self.assertEqual(submerged, {"depth_m": 4.2, "depth_ft": 13.78, "is_drying": False})

        # Drying / intertidal cell (elev > lowWaterOffsetM -> depth <= 0)
        drying = probe_depth_cell(cells["syn-drying-02"], caller_tenant="tenant-alpha")
        self.assertEqual(drying, {"depth_m": -0.6, "depth_ft": -1.97, "is_drying": True})

        # Nodata sentinel (<= -100000.0) returns None / 204
        nodata = probe_depth_cell(cells["syn-nodata-03"], caller_tenant="tenant-alpha")
        self.assertIsNone(nodata)

        # Synthetic geographic SRID rejected
        bad_srid = {**cells["syn-submerged-01"], "source_srid": 4326}
        with self.assertRaisesRegex(ValueError, "ErrBadSurvey"):
            probe_depth_cell(bad_srid, caller_tenant="tenant-alpha")

    def test_wrong_tenant_and_denied_viewer(self):
        cell = self.probe_fc["features"][0]["properties"]
        # Wrong tenant returns None under RLS isolation
        self.assertIsNone(probe_depth_cell(cell, caller_tenant="tenant-beta"))
        # Non-admin viewer denied admin ingest/delete/restore
        with self.assertRaises(PermissionError):
            probe_depth_cell(cell, caller_tenant="tenant-alpha", viewer_role="boater", admin_action=True)
        # Admin viewer succeeds
        self.assertIsNotNone(probe_depth_cell(cell, caller_tenant="tenant-alpha", viewer_role="admin", admin_action=True))

    def test_contract_covers_all_survey_kinds(self):
        kinds = {row["layer_kind"] for row in self.contract_rows}
        self.assertEqual(kinds, {"depth_raster", "sonar_raster", "survey_eelgrass", "survey_mooring_block"})

    def test_probe_points_match_web_mercator_xyz_tiles(self):
        for feat in self.probe_fc["features"]:
            lon, lat = feat["geometry"]["coordinates"]
            props = feat["properties"]
            z = props["tile_z"]
            n = 2 ** z
            expected_x = math.floor((lon + 180.0) / 360.0 * n)
            expected_y = math.floor((1.0 - math.asinh(math.tan(math.radians(lat))) / math.pi) / 2.0 * n)
            with self.subTest(cell_id=props["cell_id"]):
                self.assertEqual(props["tile_x"], expected_x)
                self.assertEqual(props["tile_y"], expected_y)

    def test_isolated_catalog_checks_pass(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "inventory/coverage").mkdir(parents=True)
            (root / "inventory/coverage/keys.json").write_text(json.dumps(["surveys"]), encoding="utf-8")
            (root / "inventory/surveys").mkdir(parents=True)
            (root / "inventory/surveys/dependencies.json").write_text(json.dumps(self.deps), encoding="utf-8")

            for rec in (self.contract, self.tile):
                dst = root / "products" / rec["owner"] / "records" / rec["id"] / f"{rec['edition']}.json"
                dst.parent.mkdir(parents=True, exist_ok=True)
                dst.write_text(json.dumps(rec), encoding="utf-8")

            for name in ("survey-layer-contract.json", "synthetic-depth-probe.geojson"):
                dst = root / "products/surveys/data" / name
                dst.parent.mkdir(parents=True, exist_ok=True)
                dst.write_bytes((ROOT / "products/surveys/data" / name).read_bytes())

            # Stub upstream reads for isolated integrity verification
            for uid, owner in (
                ("terrain.bathymetry-survey", "bathy"),
                ("survey.sidescan", "sonar"),
                ("basemap.street", "chart"),
                ("basemap.nautical", "chart"),
            ):
                stub = {
                    **self.contract,
                    "id": uid,
                    "owner": owner,
                    "consumers": [owner, "surveys"],
                    "rights": {**self.contract["rights"], "fields": []},
                    "distribution": {
                        "kind": "reference",
                        "url": "https://example.org/stub",
                        "recipe": "Isolated test stub",
                    },
                }
                dst = root / "products" / owner / "records" / uid / "2026-12-14.1.json"
                dst.parent.mkdir(parents=True, exist_ok=True)
                dst.write_text(json.dumps(stub), encoding="utf-8")

            catalog = Catalog.read(root)
            integrity(catalog)
            geospatial(catalog)
            publication(catalog)


if __name__ == "__main__":
    unittest.main()
