"""Unit and integration tests for #200 Direct-Access Global Satellite and MassGIS Aerial Imagery."""

from __future__ import annotations

import copy
import email.message
import io
import json
import tempfile
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

from maps.builders.imagery import (
    EOX_ASSET_ID,
    GIBS_ASSET_ID,
    MASSGIS_ASSET_ID,
    MASSGIS_ORTHO_BOUNDS,
    OFFLINE_BADGE_TEXT,
    UNAVAILABLE_BADGE_TEXT,
    build_imagery,
    build_imagery_manifest,
    resolve_imagery_source,
    verify_imagery_endpoints,
    verify_waterfront_landmarks,
)
from maps.builders.imagery.builder import _probe_single_tile_url
from maps.validate import validate_manifest, validate_manifest_file

ROOT = Path(__file__).resolve().parents[2]
IMAGERY_DIR = ROOT / "maps" / "builders" / "imagery"


class ImageryManifestRightsAndValidationTests(unittest.TestCase):
    """Verify #200 manifest enforces direct-only delivery, prohibited redistribution, and zero Railway hosting."""

    def test_checked_in_manifest_validates_direct_only_and_distinct_attributions(self) -> None:
        manifest_path = IMAGERY_DIR / "manifest.json"
        errors = validate_manifest_file(manifest_path, catalog_root=ROOT)
        self.assertEqual(errors, [], f"imagery manifest failed #191 validation: {errors}")

        mf = json.loads(manifest_path.read_text(encoding="utf-8"))
        assets = mf["assets"]
        self.assertEqual(len(assets), 3)

        parent_refs: set[str] = set()
        attributions: list[str] = []
        for asset in assets:
            self.assertEqual(asset["delivery_mode"], "direct")
            self.assertEqual(asset["rights"]["access"], "public")
            self.assertEqual(asset["rights"]["redistribution"], "prohibited")
            self.assertEqual(asset["crs"], "EPSG:3857")
            self.assertEqual(asset["tile_scheme"], "wmts_zyx")
            self.assertEqual(asset["quantity"], "imagery")
            self.assertNotIn(asset["quantity"], ("water_level", "tide", "inundation"))
            self.assertEqual(asset["units"], "unitless")
            self.assertIs(asset["contains_elevation_or_depth"], False)

            url = asset["url"]
            self.assertTrue(url.startswith("https://"))
            for forbidden in ("railway.app", "map-published", "/v1/maps/editions/", "pierkeeper"):
                self.assertNotIn(forbidden, url.lower())
            attributions.append(asset["rights"]["attribution"])
            for p in asset["parents"]:
                self.assertNotEqual(p["id"], "basemap.street")
                parent_refs.add(f"{p['id']}@{p['edition']}")

        self.assertEqual(parent_refs, {"imagery.satellite@2026-12-14.1", "imagery.aerial@2026-12-14.1"})
        self.assertEqual(len(set(attributions)), 3, "Expected 3 distinct provider attributions")
        joined = " | ".join(attributions).lower()
        for provider in ("nasa", "eox", "massgis"):
            self.assertIn(provider, joined)

    def test_hosted_mode_and_non_public_access_rejected_by_validator(self) -> None:
        mf = build_imagery_manifest()

        # Hosted delivery on prohibited-redistribution aerial/satellite parents MUST fail #191 validator
        for rec_id in ("imagery.aerial", "imagery.satellite"):
            mutated = copy.deepcopy(mf)
            mutated["assets"][0]["delivery_mode"] = "hosted"
            mutated["assets"][0]["sha256"] = "a" * 64
            mutated["assets"][0]["size_bytes"] = 65536
            mutated["assets"][0]["url"] = f"https://maps.provincetown-ma.gov/v1/maps/editions/{rec_id}/2026-12-16.1/img.pmtiles"
            mutated["assets"][0]["parents"] = [{"id": rec_id, "edition": "2026-12-14.1"}]
            self.assertTrue(
                validate_manifest(mutated, catalog_root=ROOT),
                f"Expected hosted delivery_mode on {rec_id} to be rejected",
            )

        # Non-public access rights MUST fail #191 validator
        for bad_access in ("restricted", "reference-only", "unknown"):
            mutated = copy.deepcopy(mf)
            mutated["assets"][0]["rights"]["access"] = bad_access
            self.assertTrue(
                validate_manifest(mutated, catalog_root=ROOT),
                f"Expected access={bad_access!r} to be rejected",
            )

    def test_waterfront_landmarks_and_satellite_enclosure(self) -> None:
        mf = build_imagery_manifest()
        cp_doc = json.loads((ROOT / "standards" / "reference" / "control-points.json").read_text(encoding="utf-8"))
        report = verify_waterfront_landmarks(mf, cp_doc)

        self.assertEqual(report["massgis_crs"], "EPSG:3857")
        self.assertEqual(tuple(report["massgis_bounds"]), MASSGIS_ORTHO_BOUNDS)
        self.assertTrue(report["all_landmarks_inside_massgis"])
        self.assertTrue(report["satellite_strictly_encloses_massgis"])
        lm_ids = {item["id"] for item in report["landmarks"]}
        self.assertEqual(lm_ids, {"macmillan_pier_t_head", "long_point_light", "pilgrim_monument"})


class ImageryTransitionAndFallbackTests(unittest.TestCase):
    """Verify zoom transitions (z4/z10/z15), offshore 404 fallback, and 503/offline vector fallback."""

    def test_zoom_transitions_gibs_eox_massgis_at_macmillan_pier(self) -> None:
        mf = build_imagery_manifest()
        lon, lat = (-70.184311611, 42.050976855)

        r4 = resolve_imagery_source(lon, lat, 4, manifest=mf)
        self.assertEqual(r4["mode"], "direct_imagery")
        self.assertEqual(r4["asset_id"], GIBS_ASSET_ID)
        self.assertIn("gibs.earthdata.nasa.gov", r4["tile_url"])

        r10 = resolve_imagery_source(lon, lat, 10, manifest=mf)
        self.assertEqual(r10["mode"], "direct_imagery")
        self.assertEqual(r10["asset_id"], EOX_ASSET_ID)
        self.assertIn("tiles.maps.eox.at", r10["tile_url"])

        r15 = resolve_imagery_source(lon, lat, 15, manifest=mf)
        self.assertEqual(r15["mode"], "direct_imagery")
        self.assertEqual(r15["asset_id"], MASSGIS_ASSET_ID)
        self.assertIn("tiles.arcgis.com", r15["tile_url"])
        self.assertIs(r15["imagery_available"], True)

    def test_offshore_404_falls_back_to_eox_and_gibs(self) -> None:
        mf = build_imagery_manifest()
        # Offshore Cape Cod Bay outside MassGIS bounds [-70.2585, 42.023, -70.1393, 42.0902]
        r_off = resolve_imagery_source(-69.5, 42.0, 15, manifest=mf)
        self.assertEqual(r_off["mode"], "direct_imagery")
        self.assertEqual(r_off["asset_id"], EOX_ASSET_ID)
        self.assertEqual(r_off["fallback_from"], MASSGIS_ASSET_ID)
        self.assertEqual(r_off["fallback_reason"], "outside_massgis_coverage_404")
        self.assertIs(r_off["overzoom"], True)

        # Inside MassGIS bounds but MassGIS returns 404 -> falls back to EOX
        r_404 = resolve_imagery_source(
            -70.1843,
            42.0510,
            15,
            manifest=mf,
            provider_status={MASSGIS_ASSET_ID: 404},
        )
        self.assertEqual(r_404["asset_id"], EOX_ASSET_ID)

        # MassGIS + EOX both 503 -> falls back to NASA GIBS
        r_gibs = resolve_imagery_source(
            -70.1843,
            42.0510,
            15,
            manifest=mf,
            provider_status={MASSGIS_ASSET_ID: 503, EOX_ASSET_ID: 503},
        )
        self.assertEqual(r_gibs["asset_id"], GIBS_ASSET_ID)

    def test_upstream_503_and_offline_trigger_vector_fallback_with_unavailable_badge(self) -> None:
        mf = build_imagery_manifest()

        r_503 = resolve_imagery_source(
            -70.1843,
            42.0510,
            15,
            manifest=mf,
            provider_status={MASSGIS_ASSET_ID: 503, EOX_ASSET_ID: 503, GIBS_ASSET_ID: 503},
        )
        self.assertEqual(r_503["mode"], "vector_fallback")
        self.assertIs(r_503["imagery_available"], False)
        self.assertIsNone(r_503["asset_id"])
        self.assertEqual(r_503["badge_text"], UNAVAILABLE_BADGE_TEXT)
        self.assertIn("imagery unavailable", r_503["badge_text"].lower())

        r_offline = resolve_imagery_source(-70.1843, 42.0510, 15, manifest=mf, online=False)
        self.assertEqual(r_offline["mode"], "vector_fallback")
        self.assertIs(r_offline["imagery_available"], False)
        self.assertEqual(r_offline["reason"], "offline")
        self.assertEqual(r_offline["badge_text"], OFFLINE_BADGE_TEXT)
        self.assertIn("imagery unavailable", r_offline["badge_text"].lower())

    def test_offline_builder_produces_valid_manifest_and_policy_without_storing_tiles(self) -> None:
        with tempfile.TemporaryDirectory(prefix="ptown_imagery_test_") as tmp:
            out_dir = Path(tmp)
            res = build_imagery(mode="offline", out_dir=out_dir, catalog_root=ROOT)
            self.assertEqual(res["asset_count"], 3)
            self.assertTrue(res["all_direct"])
            self.assertTrue(res["all_prohibited_redistribution"])
            self.assertTrue(res["landmarks_verified"])
            self.assertTrue(res["satellite_encloses_massgis"])

            # Verify zero binary image/pmtiles files emitted
            files = sorted(p.name for p in out_dir.rglob("*") if p.is_file())
            self.assertEqual(files, ["imagery_policy.json", "manifest.json"])

            policy = json.loads((out_dir / "imagery_policy.json").read_text(encoding="utf-8"))
            self.assertIs(policy["delivery_policy"]["railway_hosting_allowed"], False)
            self.assertIs(policy["water_plane_caveat"]["is_tide_gauge"], False)
            self.assertEqual(policy["water_plane_caveat"]["quantity"], "imagery")

    def test_probe_single_tile_url_closes_http_error_and_handles_network_errors(self) -> None:
        # 200 OK JPEG probe
        class _FakeResp:
            status = 200

            def __init__(self) -> None:
                self.headers = email.message.Message()
                self.headers["Content-Type"] = "image/jpeg"
                self.headers["Access-Control-Allow-Origin"] = "*"
                self.headers["Cache-Control"] = "public, max-age=3600"

            def read(self) -> bytes:
                return b"\xff\xd8\xff\xe0TESTJPEG"

            def __enter__(self) -> _FakeResp:
                return self

            def __exit__(self, *_args: object) -> None:
                return None

        with mock.patch("urllib.request.urlopen", return_value=_FakeResp()):
            ok_probe = _probe_single_tile_url(
                "https://tiles.maps.eox.at/wmts/1.0.0/s2cloudless-2024_3857/default/g/10/377/312.jpg",
                timeout=5.0,
                origin="https://town-of-provincetown.github.io",
            )
        self.assertEqual(ok_probe["status"], 200)
        self.assertEqual(ok_probe["image_format_detected"], "jpeg")
        self.assertIs(ok_probe["tiles_stored_locally"], False)

        # HTTPError (503 and 404): verify response fp is closed in finally block (zero leaked FDs)
        for code in (404, 503):
            fp = io.BytesIO(b"error body")
            hdrs = email.message.Message()
            hdrs["Content-Type"] = "text/plain"
            err = urllib.error.HTTPError("https://example.invalid/tile.jpg", code, "Err", hdrs, fp)
            with mock.patch("urllib.request.urlopen", side_effect=err):
                res = _probe_single_tile_url(
                    "https://example.invalid/tile.jpg",
                    timeout=5.0,
                    origin="https://town-of-provincetown.github.io",
                )
            self.assertEqual(res["status"], code)
            self.assertIs(res["tiles_stored_locally"], False)
            self.assertTrue(fp.closed, f"HTTPError({code}) response stream must be closed")

        # Network errors (URLError, TimeoutError, OSError) return structured status=None dict
        for exc_obj, expected_type in (
            (urllib.error.URLError("DNS failure"), "URLError"),
            (TimeoutError("timed out"), "TimeoutError"),
            (OSError("network unreachable"), "OSError"),
        ):
            with mock.patch("urllib.request.urlopen", side_effect=exc_obj):
                res = _probe_single_tile_url(
                    "https://example.invalid/tile.jpg",
                    timeout=5.0,
                    origin="https://town-of-provincetown.github.io",
                )
            self.assertIsNone(res["status"])
            self.assertEqual(res["error_type"], expected_type)
            self.assertTrue(len(res["error"]) > 0)
            self.assertIs(res["tiles_stored_locally"], False)

    def test_verify_imagery_endpoints_marks_degraded_on_timeout_without_crashing(self) -> None:
        mf = build_imagery_manifest()
        with mock.patch("urllib.request.urlopen", side_effect=TimeoutError("upstream timeout")):
            report = verify_imagery_endpoints(mf, timeout=1.0)
        self.assertEqual(report["status"], "degraded")
        self.assertIs(report["all_expected_statuses_matched"], False)
        self.assertIs(report["tiles_cached_or_mirrored"], False)
        self.assertEqual(len(report["probes"]), 5)
        for probe in report["probes"].values():
            self.assertIsNone(probe["status"])
            self.assertEqual(probe["error_type"], "TimeoutError")
            self.assertIs(probe["tiles_stored_locally"], False)

    def test_checked_in_imagery_policy_matches_manifest_and_prohibits_hosting(self) -> None:
        policy = json.loads((IMAGERY_DIR / "imagery_policy.json").read_text(encoding="utf-8"))
        mf = json.loads((IMAGERY_DIR / "manifest.json").read_text(encoding="utf-8"))
        self.assertIs(policy["delivery_policy"]["railway_hosting_allowed"], False)
        self.assertIs(policy["delivery_policy"]["server_mirroring_allowed"], False)
        self.assertIs(policy["water_plane_caveat"]["is_tide_gauge"], False)
        self.assertIs(policy["live_endpoint_verification"]["tiles_cached_or_mirrored"], False)
        self.assertEqual(
            [p["asset_id"] for p in policy["providers"]],
            [a["id"] for a in mf["assets"]],
        )


if __name__ == "__main__":
    unittest.main()
