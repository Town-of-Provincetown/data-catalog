"""Tests for V5.3 spatial weather pipeline (#206)."""

from __future__ import annotations

import json
import math
import tempfile
import unittest
from pathlib import Path

from forecast.regions import REGION_ORDER
from forecast.spatial.audit import ECMWF_PRIMARY_MIRROR, run_source_audit
from forecast.spatial.builder import build_spatial_artifacts, load_spatial_bundle
from forecast.spatial.manifest import build_combined_manifest, build_spatial_assets
from forecast.spatial.publish import verify_rejection_guards
from forecast.spatial.sampler import (
    circular_lerp_deg,
    compare_with_provider_samples,
    compute_mslp_tendency_3h,
    is_outside_model_coverage,
    rotate_hrrr_wind_lcc_to_earth,
    sample_grid_bilinear,
)
from forecast.spatial.stations import normalize_kpvc_metar, normalize_pvhm3_observation, normalize_usgs_observation
from forecast.spatial.validator import SpatialValidationError, validate_spatial_bundle
from maps.pipeline.publish import publish_edition
from maps.pipeline.rollback import rollback_edition
from maps.pipeline.stage import stage_candidate

REPO_ROOT = Path(__file__).resolve().parents[2]


class SpatialWeatherPipelineTests(unittest.TestCase):
    def test_audit_excludes_prohibited_and_uses_ecmwf_gcp_mirror(self) -> None:
        audit = run_source_audit(REPO_ROOT)
        self.assertEqual(audit["audited_dataset_count"], 11)
        self.assertFalse(audit["allow_station_to_grid_extrapolation"])
        self.assertEqual(audit["ecmwf_mirror_policy"]["primary"], ECMWF_PRIMARY_MIRROR)
        excluded_ids = {item["id"] for item in audit["excluded_sources"]}
        self.assertEqual(excluded_ids, {"wind.model", "water.waves"})

    def test_hrrr_rotation_circular_lerp_and_boundaries(self) -> None:
        u_e, v_n = rotate_hrrr_wind_lcc_to_earth(0.0, 10.0, -70.1822)
        self.assertAlmostEqual(math.hypot(u_e, v_n), 10.0, places=5)
        self.assertTrue(is_outside_model_coverage("hrrr", -60.5, 42.0))
        self.assertFalse(is_outside_model_coverage("hrrr", -70.18, 42.05))
        self.assertEqual(circular_lerp_deg(355.0, 5.0, 0.5), 0.0)
        self.assertIsNone(sample_grid_bilinear([-70.2, -70.1], [42.0, 42.1], [1.0, None, 2.0, 3.0], -70.15, 42.05))

    def test_mslp_tendency_no_negative_zero_and_station_datums(self) -> None:
        times = ["2026-12-14T18:00:00Z", "2026-12-14T21:00:00Z"]
        t0 = compute_mslp_tendency_3h([1012.0, 1012.0], times, 0, "20261214T1800Z")
        self.assertFalse(t0["available"])
        t1 = compute_mslp_tendency_3h([1012.0, 1012.0], times, 1, "20261214T1800Z")
        self.assertEqual(t1["delta_3h_hpa"], 0.0)
        self.assertFalse(math.copysign(1.0, t1["delta_3h_hpa"]) < 0)

        usgs = normalize_usgs_observation({"water_level_ft": 3.4})
        pvhm3 = normalize_pvhm3_observation({"primary": -999.0})
        kpvc = normalize_kpvc_metar({"wind_speed_kt": 14.0, "wind_gust_kt": None})
        self.assertEqual(usgs["datum"], "NAVD88")
        self.assertIsNone(pvhm3["value"])
        self.assertFalse(kpvc["gust_reported"])

    def test_build_validate_provider_parity_and_local_atomic_rollback(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            pack_dir = tmp_path / "packs"
            built = build_spatial_artifacts(
                edition="2026-12-16.6",
                catalog_root=REPO_ROOT,
                pack_out_dir=pack_dir,
                write_repo_artifacts=False,
            )
            packs = load_spatial_bundle(pack_dir)
            summary = validate_spatial_bundle(packs, enforce_freshness=False)
            self.assertEqual(summary["models_checked"], 11)
            self.assertEqual(summary["views_checked"], 11 * len(REGION_ORDER))
            guards = verify_rejection_guards(built, pack_dir)
            self.assertTrue(all(guards.values()))

            # Provider sample parity check against harbor V3 values
            wind_view = packs["weather.wind-10m"]["models"]["hrrr"]["views"]["harbor"]
            expected = wind_view["data"]["wind_speed_kt"][0][0]
            cmp_res = compare_with_provider_samples(
                wind_view,
                "wind_speed_kt",
                0,
                [{"lon": wind_view["grid"]["longitudes"][0], "lat": wind_view["grid"]["latitudes"][0], "expected": expected}],
            )
            self.assertTrue(cmp_res["passed"])

            # Validate M1 manifest & local atomic publish + rollback
            base = json.loads((REPO_ROOT / "browser" / "maps" / "manifest.json").read_text(encoding="utf-8"))
            assets_only = build_spatial_assets(built, edition="2026-12-16.6", base_url="https://maps-delivery-production.up.railway.app")
            m6 = build_combined_manifest({"edition": "2026-12-16.5", "assets": []}, assets_only, edition="2026-12-16.6", catalog_root=REPO_ROOT)
            self.assertEqual(len(m6["assets"]), 3)
            m7 = build_combined_manifest({"edition": "2026-12-16.6", "assets": []}, assets_only, edition="2026-12-16.7", catalog_root=REPO_ROOT)
            for a in m7["assets"]:
                a["edition"] = "2026-12-16.7"
                a["url"] = a["url"].replace("/2026-12-16.6/", "/2026-12-16.7/")

            cand = tmp_path / "cand"
            pub = tmp_path / "pub"
            arts = {a["id"]: pack_dir / a["url"].rsplit("/", 1)[-1] for a in m6["assets"]}
            stage_candidate(cand, manifest=m6, artifacts=arts, build_id="b6")
            publish_edition(cand, pub, manifest=m6, edition="2026-12-16.6", catalog_root=REPO_ROOT, build_id="b6")
            arts7 = {a["id"]: pack_dir / a["url"].rsplit("/", 1)[-1] for a in m7["assets"]}
            stage_candidate(cand, manifest=m7, artifacts=arts7, build_id="b7")
            publish_edition(cand, pub, manifest=m7, edition="2026-12-16.7", catalog_root=REPO_ROOT, build_id="b7")
            rb = rollback_edition(pub, "2026-12-16.6", expected_current="2026-12-16.7", catalog_root=REPO_ROOT)
            self.assertEqual(rb["edition"], "2026-12-16.6")


if __name__ == "__main__":
    unittest.main()
