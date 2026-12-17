"""Tests for V5.4 benchmark-verified datums and Priority-Flood grid builder (#210)."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from maps.builders.flood.builder import DEFAULT_MACMILLAN_FLOOD_DIR, build_flood_grids
from maps.builders.flood.reach import compute_priority_flood_reach
from maps.builders.flood.grid import decode_int16_grid, encode_int16_grid
from maps.datums.convert import VerticalDatumError, convert_water_level
from maps.validate import validate_manifest

REPO_ROOT = Path(__file__).resolve().parents[2]


class DatumsAndFloodTests(unittest.TestCase):
    def test_q3b_verified_datum_offsets_and_fail_closed_guards(self) -> None:
        r1 = convert_water_level(10.0, "MLLW", "NAVD88", epoch="1983-2001", lon=-70.1822, lat=42.0497)
        self.assertAlmostEqual(r1["value_ft"], 4.538, places=4)
        self.assertAlmostEqual(r1["offset_applied_ft"], -5.462, places=4)

        r2 = convert_water_level(0.0, "MLW", "MLLW", epoch="1983-2001", lon=-70.1822, lat=42.0497)
        self.assertAlmostEqual(r2["value_ft"], 0.328, places=4)

        r3 = convert_water_level(0.0, "NAVD88", "MLW", epoch="1988", lon=-70.1822, lat=42.0497)
        self.assertAlmostEqual(r3["value_ft"], 5.134, places=4)

        for bad_kwargs in (
            {"from_datum": "MSL", "to_datum": "NAVD88"},
            {"from_datum": "MLLW", "to_datum": "NGVD29"},
            {"from_datum": "MLLW", "to_datum": "NAVD88", "epoch": "1960-1978"},
            {"from_datum": "MLLW", "to_datum": "NAVD88", "lon": -68.0, "lat": 42.05},
            {"from_datum": "MLLW", "to_datum": "NAVD88", "units": "m"},
        ):
            with self.assertRaises(VerticalDatumError):
                convert_water_level(10.0, **bad_kwargs)

    def test_flood_builder_manifest_parity_and_priority_flood(self) -> None:
        import numpy as np
        # Self-contained Priority-Flood synthetic check (runs everywhere including CI)
        dem = np.full((5, 5), 5.0, dtype=np.float64)
        dem[0, 2] = -4.0  # sea seed on north border
        dem[1, 2] = 1.0   # sill
        dem[2, 2] = -1.0  # connected basin behind sill
        dem[3, 3] = 0.0   # isolated depression surrounded by 5.0 rim
        reach = compute_priority_flood_reach(dem)
        self.assertAlmostEqual(float(reach[2, 2]), 1.0, places=4)
        self.assertAlmostEqual(float(reach[3, 3]), 5.0, places=4)

        manifest_doc = json.loads((REPO_ROOT / "maps/builders/flood/manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(validate_manifest(manifest_doc, catalog_root=REPO_ROOT), [])
        parity_doc = json.loads((REPO_ROOT / "maps/builders/flood/parity_report.json").read_text(encoding="utf-8"))
        self.assertEqual(parity_doc["resolutions"]["core"]["matching_cells"], 196608)
        self.assertEqual(parity_doc["resolutions"]["town"]["matching_cells"], 196608)

        if DEFAULT_MACMILLAN_FLOOD_DIR.is_dir():
            with tempfile.TemporaryDirectory() as tmp:
                res = build_flood_grids(
                    edition="2026-12-16.8",
                    catalog_root=REPO_ROOT,
                    bin_out_dir=tmp,
                    write_repo_metadata=False,
                )
                self.assertTrue(res["parity_report"]["resolutions"]["core"]["exact_bytes"])
                self.assertTrue(res["parity_report"]["resolutions"]["town"]["exact_bytes"])

    def test_nodata_decoded_before_scaling(self) -> None:
        import numpy as np
        arr = np.full((384, 512), 5.0, dtype=np.float64)
        arr[0, 0] = float("nan")
        raw = encode_int16_grid(arr)
        dec = decode_int16_grid(raw)
        self.assertTrue(np.isnan(dec[0, 0]))
        self.assertAlmostEqual(float(dec[0, 1]), 5.0, places=3)


if __name__ == "__main__":
    unittest.main()
