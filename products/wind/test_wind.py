"""Verification tests for the wind (#7) catalog survey."""

import base64
import csv
import gzip
import hashlib
import json
import struct
import unittest
from pathlib import Path

from products.wind.unpack_wind_and_tide import (
    decode_grid,
    extract_embedded_payload,
    reach_mllw_assumed,
)

ROOT = Path(__file__).resolve().parents[2]
WIND_DIR = ROOT / "products" / "wind"
INV_DIR = ROOT / "inventory" / "wind"


def load_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


class WindCatalogTests(unittest.TestCase):
    def test_records_and_manifest(self):
        manifest = load_json(INV_DIR / "dependencies.json")
        self.assertEqual(manifest["consumer"], "wind")
        reads = {(r["id"], r["edition"]) for r in manifest["reads"]}
        self.assertIn(("property.buildings", "2026-12-14.1"), reads)
        self.assertIn(("infrastructure.roads", "2026-12-14.1"), reads)
        self.assertIn(("flood.reach", "2026-12-14.1"), reads)

        for rec_id in ("demo.wind-field", "demo.tide-surge", "demo.extra-water"):
            rec = load_json(WIND_DIR / "records" / rec_id / "2026-12-14.1.json")
            self.assertEqual(rec["owner"], "wind")
            self.assertEqual(rec["consumers"], ["wind"])
            self.assertTrue(rec["synthetic"])
            self.assertIn((rec_id, "2026-12-14.1"), reads)
            artifact = WIND_DIR / rec["distribution"]["path"]
            self.assertEqual(
                hashlib.sha256(artifact.read_bytes()).hexdigest(),
                rec["distribution"]["sha256"],
            )

    def test_wind_field_direction_convention(self):
        rec = load_json(WIND_DIR / "records" / "demo.wind-field" / "2026-12-14.1.json")
        path = WIND_DIR / rec["distribution"]["path"]
        with path.open(encoding="utf-8", newline="") as handle:
            rows = list(csv.DictReader(handle))
        self.assertGreater(len(rows), 0)
        models = {row["model"] for row in rows}
        self.assertEqual(models, {"ECMWF", "GFS", "HRRR", "ICON"})
        for row in rows:
            deg_from = int(row["wind_from_deg"])
            deg_toward = int(row["particle_toward_deg"])
            self.assertEqual((deg_from + 180) % 360, deg_toward)
            self.assertEqual(set(row.keys()), set(rec["rights"]["fields"]))

    def test_tide_surge_and_extra_water_samples(self):
        tide_rec = load_json(WIND_DIR / "records" / "demo.tide-surge" / "2026-12-14.1.json")
        with (WIND_DIR / tide_rec["distribution"]["path"]).open(encoding="utf-8", newline="") as handle:
            tide_rows = list(csv.DictReader(handle))
        self.assertGreater(len(tide_rows), 90)
        for row in tide_rows:
            astro = float(row["astro_tide_ft_mllw"])
            surge = float(row["storm_surge_ft"])
            total = float(row["total_water_ft_mllw"])
            self.assertAlmostEqual(astro + surge, total, places=3)

        extra_rec = load_json(WIND_DIR / "records" / "demo.extra-water" / "2026-12-14.1.json")
        extra_rows = load_json(WIND_DIR / extra_rec["distribution"]["path"])
        for row in extra_rows:
            self.assertEqual(row["footprints_total"], 3282)
            self.assertEqual(row["roads_total"], 785)
            self.assertEqual(row["core_cells"], 512 * 384)
            self.assertEqual(row["town_cells"], 512 * 384)
            self.assertEqual(row["local_offset_assumed_ft"], 5.28)
            self.assertTrue(row["synthetic"])

    def test_unpack_roundtrip_synthetic_payload(self):
        zeros = base64.b64encode(struct.pack(f"<{512 * 384}h", *([100] * (512 * 384)))).decode("ascii")
        payload = {"core": zeros, "town": zeros, "homes": [], "roads": []}
        blob = base64.b64encode(gzip.compress(json.dumps(payload).encode("utf-8"))).decode("ascii")
        html = f"<script>const b=atob('{blob}');</script>"
        decoded = extract_embedded_payload(html)
        core = decode_grid(decoded["core"])
        town = decode_grid(decoded["town"])
        # 100 * 0.02 = 2.00 ft NAVD88 + 5.28 = 7.28 ft MLLW assumed
        self.assertAlmostEqual(reach_mllw_assumed(0.0, 0.0, core, town), 7.28, places=4)


if __name__ == "__main__":
    unittest.main()
