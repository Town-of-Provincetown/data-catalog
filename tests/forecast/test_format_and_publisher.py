"""Tests for V3 shared forecast format, regional coverage, DST timelines, cursor, and rollback."""

from __future__ import annotations

import hashlib
import json
import tempfile
import unittest
from pathlib import Path

from forecast.publisher import ensure_empty_catalog, publish_run, rollback_run
from forecast.regions import REGIONS, build_region_grid, compute_view_coverage
from forecast.timegrid import interpolate_at_cursor, map_window_to_utc, parse_eastern_wall_time, to_eastern
from forecast.units import uv_to_wind
from forecast.validator import validate_catalog_index, validate_manifest, validate_subset, verify_run_checksums

ROOT = Path(__file__).resolve().parents[2]


def _make_run_bundle(
    *,
    dataset: str = "forecast.wind.test",
    run_id: str = "20261214T1800Z",
    run_time: str = "2026-12-14T18:00:00Z",
    issued_at: str = "2026-12-14T21:30:00Z",
    expires_at: str = "2026-12-15T06:00:00Z",
    valid_times: list[str] | None = None,
    domain_bbox: tuple[float, float, float, float] = (-180.0, -90.0, 180.0, 90.0),
    complete: bool = True,
    mixed_runs: bool = False,
    synthetic: bool = False,
    data_kind: str = "forecast",
    speed_offset: float = 0.0,
) -> tuple[dict, dict]:
    vt = valid_times or ["2026-12-14T18:00:00Z", "2026-12-14T21:00:00Z", "2026-12-15T00:00:00Z"]
    subsets = {}
    coverage = {}
    for region_id in REGIONS:
        lons, lats = build_region_grid(region_id)
        cov = compute_view_coverage(
            region_id,
            lons,
            lats,
            domain_bbox_wgs84=domain_bbox,
            domain_gap_note="Outside regional CONUS domain" if domain_bbox[2] < -10.0 else None,
        )
        coverage[region_id] = {
            "status": cov["status"],
            "covered_bbox_wgs84": cov["covered_bbox_wgs84"],
            "point_count": cov["point_count"],
            "valid_point_count": cov["valid_point_count"],
            "masked_or_gap_points": cov["masked_or_gap_points"],
            "gaps": cov["gaps"],
        }
        n_pts = len(lons) * len(lats)
        in_mask = [
            domain_bbox[0] <= lon <= domain_bbox[2] and domain_bbox[1] <= lat <= domain_bbox[3]
            for lat in lats
            for lon in lons
        ]
        u_grid = [[(5.0 + speed_offset if m else None) for m in in_mask] for _ in vt]
        v_grid = [[(2.0 if m else None) for m in in_mask] for _ in vt]
        s_grid = [[(round((10.5 + speed_offset), 2) if m else None) for m in in_mask] for _ in vt]

        pier_in = domain_bbox[0] <= -70.1822 <= domain_bbox[2] and domain_bbox[1] <= 42.0497 <= domain_bbox[3]
        atl_in = domain_bbox[0] <= -50.0 <= domain_bbox[2] and domain_bbox[1] <= 40.0 <= domain_bbox[3]
        stations = {
            "macmillan_pier": {
                "name": "MacMillan Pier (PVHM3)",
                "lon": -70.1822,
                "lat": 42.0497,
                "in_coverage": pier_in,
                "status": "available" if pier_in else "outside_coverage",
                "reason": None if pier_in else "Outside model domain",
                "series": [
                    uv_to_wind(5.0 + speed_offset, 2.0) | {"wind_gust_kt": 14.0 + speed_offset}
                    for _ in vt
                ]
                if pier_in
                else [],
            },
            "east_north_atlantic": {
                "name": "Eastern North Atlantic",
                "lon": -50.0,
                "lat": 40.0,
                "in_coverage": atl_in,
                "status": "available" if atl_in else "outside_coverage",
                "reason": None if atl_in else "Outside model domain",
                "series": [uv_to_wind(5.0 + speed_offset, 2.0) for _ in vt] if atl_in else [],
            },
        }
        subsets[region_id] = {
            "schema_version": 1,
            "dataset": dataset,
            "run_id": run_id,
            "layer": "wind",
            "region": region_id,
            "model": "Test Atmospheric Model",
            "model_id": "test-model",
            "provider": "Test Provider",
            "data_kind": data_kind,
            "synthetic": synthetic,
            "run_time": run_time,
            "issued_at": issued_at,
            "retrieved_at": issued_at,
            "expires_at": expires_at,
            "native_step_seconds": 10800,
            "valid_times": vt,
            "units": {"u10_ms": "m/s", "v10_ms": "m/s", "wind_speed_kt": "kn"},
            "conventions": {"direction_convention": "meteorological_from_deg_true"},
            "coverage": cov,
            "grid": {
                "crs": "EPSG:4326",
                "native_crs": "EPSG:4326",
                "resolution": "test",
                "longitudes": lons,
                "latitudes": lats,
                "shape": [len(lats), len(lons)],
            },
            "missing_value": None,
            "fields": ["u10_ms", "v10_ms", "wind_speed_kt"],
            "data": {"u10_ms": u_grid, "v10_ms": v_grid, "wind_speed_kt": s_grid},
            "stations": stations,
            "provenance": {"catalog_record_id": dataset, "catalog_edition": "2026-12-15.1"},
            "attribution": "Test Attribution",
            "license": "CC0-1.0",
            "limitations": ["Test limitation."],
        }
        assert n_pts == len(lons) * len(lats)

    manifest = {
        "schema_version": 1,
        "dataset": dataset,
        "run_id": run_id,
        "layer": "wind",
        "model": "Test Atmospheric Model",
        "model_id": "test-model",
        "provider": "Test Provider",
        "data_kind": data_kind,
        "synthetic": synthetic,
        "run_time": run_time,
        "issued_at": issued_at,
        "retrieved_at": issued_at,
        "expires_at": expires_at,
        "valid_from": vt[0],
        "valid_to": vt[-1],
        "valid_times": vt,
        "native_step_seconds": 10800,
        "units": {"u10_ms": "m/s", "v10_ms": "m/s", "wind_speed_kt": "kn"},
        "conventions": {"direction_convention": "meteorological_from_deg_true"},
        "grid": {
            "crs": "EPSG:4326",
            "native_crs": "EPSG:4326",
            "resolution": "test",
            "axes": ["longitude", "latitude"],
            "domain_bbox_wgs84": list(domain_bbox),
            "horizon_hours": 6,
            "cycle_hours": 6,
        },
        "coverage": coverage,
        "provenance": {
            "catalog_record_id": dataset,
            "catalog_edition": "2026-12-15.1",
            "upstream_urls": ["https://example.org/test"],
            "source_cycle": "18Z",
            "recipe": "tests.forecast",
        },
        "license": "CC0-1.0",
        "attribution": "Test Attribution",
        "redistribution": "permitted",
        "limitations": ["Test limitation."],
        "missing_value": None,
        "completeness": {
            "expected_steps": [0, 3, 6],
            "present_steps": [0, 3, 6] if complete else [0, 6],
            "missing_steps": [] if complete else [3],
            "complete": complete,
            "mixed_runs": mixed_runs,
            "run_times_found": [run_time] if not mixed_runs else [run_time, "2026-12-14T12:00:00Z"],
        },
        "subsets": {},
    }
    return manifest, subsets


class FormatAndPublisherTests(unittest.TestCase):
    def test_examples_validate_against_schemas(self) -> None:
        ex_dir = ROOT / "docs" / "forecast" / "examples"
        manifest = json.loads((ex_dir / "manifest-example.json").read_text(encoding="utf-8"))
        subset = json.loads((ex_dir / "subset-example.json").read_text(encoding="utf-8"))
        validate_manifest(manifest)
        validate_subset(subset)

        idx = json.loads((ROOT / "browser" / "data" / "forecasts" / "index.json").read_text(encoding="utf-8"))
        validate_catalog_index(idx)

    def test_five_regions_and_explicit_conus_gap(self) -> None:
        manifest, subsets = _make_run_bundle(domain_bbox=(-134.1, 21.1, -60.9, 52.6))
        self.assertEqual(manifest["coverage"]["harbor"]["status"], "full")
        self.assertEqual(manifest["coverage"]["cape-cod-bay"]["status"], "full")
        self.assertEqual(manifest["coverage"]["new-england"]["status"], "full")
        self.assertEqual(manifest["coverage"]["northeast"]["status"], "full")
        self.assertEqual(manifest["coverage"]["north-atlantic"]["status"], "partial")
        self.assertGreater(manifest["coverage"]["north-atlantic"]["masked_or_gap_points"], 0)
        self.assertTrue(manifest["coverage"]["north-atlantic"]["gaps"])
        self.assertEqual(subsets["north-atlantic"]["stations"]["east_north_atlantic"]["status"], "outside_coverage")

    def test_windows_12_24_48_and_eastern_dst_transitions(self) -> None:
        for hours in (12, 24, 48):
            win = map_window_to_utc("2026-12-14T18:00:00Z", hours)
            self.assertEqual(len(win["cursor_ticks"]), hours * 4 + 1)

        # Spring forward: 2026-03-08 06:45Z (01:45 EST) -> 07:00Z (03:00 EDT)
        spring = map_window_to_utc("2026-03-08T06:00:00Z", 12)
        labels = {t["utc"]: t for t in spring["cursor_ticks"]}
        self.assertEqual(labels["2026-03-08T06:45:00Z"]["tz_abbr"], "EST")
        self.assertEqual(labels["2026-03-08T06:45:00Z"]["utc_offset"], "-05:00")
        self.assertEqual(labels["2026-03-08T07:00:00Z"]["tz_abbr"], "EDT")
        self.assertEqual(labels["2026-03-08T07:00:00Z"]["utc_offset"], "-04:00")
        with self.assertRaises(ValueError):
            parse_eastern_wall_time("2026-03-08T02:30:00")

        # Fall back: 2026-11-01 05:30Z (01:30 EDT fold=0) vs 06:30Z (01:30 EST fold=1)
        edt_info = to_eastern("2026-11-01T05:30:00Z")
        est_info = to_eastern("2026-11-01T06:30:00Z")
        self.assertEqual((edt_info["tz_abbr"], edt_info["fold"]), ("EDT", 0))
        self.assertEqual((est_info["tz_abbr"], est_info["fold"]), ("EST", 1))
        self.assertEqual(parse_eastern_wall_time("2026-11-01T01:30:00", fold=0), parse_eastern_wall_time("2026-11-01T01:30:00", fold=0))

    def test_15min_cursor_interpolation_labeling_and_wraparound(self) -> None:
        times = ["2026-12-14T18:00:00Z", "2026-12-14T21:00:00Z"]
        # North-northwest 350 deg -> North-northeast 10 deg should interpolate through 0 deg, NOT 180 deg!
        series = [
            {"u10_ms": 1.736, "v10_ms": -9.848, "wind_speed_kt": 19.44, "wind_from_deg": 350.0, "wind_gust_kt": 24.0},
            {"u10_ms": -1.736, "v10_ms": -9.848, "wind_speed_kt": 19.44, "wind_from_deg": 10.0, "wind_gust_kt": 28.0},
        ]
        exact = interpolate_at_cursor(times, series, "2026-12-14T18:00:00Z", kind="wind_vector", native_step_seconds=10800)
        self.assertTrue(exact["available"])
        self.assertFalse(exact["interpolated"])
        self.assertEqual(exact["method"], "native_exact")
        self.assertEqual(exact["native_timestamps"], times)

        mid = interpolate_at_cursor(times, series, "2026-12-14T19:30:00Z", kind="wind_vector", native_step_seconds=10800)
        self.assertTrue(mid["available"])
        self.assertTrue(mid["interpolated"])
        self.assertEqual(mid["method"], "vector_linear_15m_from_native")
        self.assertEqual(mid["bracket_times"], times)
        self.assertEqual(mid["value"]["wind_from_deg"], 0.0)
        self.assertEqual(mid["value"]["wind_gust_kt"], 26.0)

        outside = interpolate_at_cursor(times, series, "2026-12-15T00:00:00Z", kind="wind_vector", native_step_seconds=10800)
        self.assertFalse(outside["available"])
        self.assertEqual(outside["reason"], "outside_horizon")

    def test_publish_rejects_incomplete_mixed_or_synthetic_and_supports_rollback(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "forecasts"
            ensure_empty_catalog(root)

            bad_incomplete, subs_i = _make_run_bundle(complete=False)
            with self.assertRaises(ValueError):
                publish_run(root, bad_incomplete, subs_i)

            bad_mixed, subs_m = _make_run_bundle(mixed_runs=True)
            with self.assertRaises(ValueError):
                publish_run(root, bad_mixed, subs_m)

            bad_syn, subs_s = _make_run_bundle(synthetic=True, data_kind="simulation")
            with self.assertRaises(ValueError):
                publish_run(root, bad_syn, subs_s)

            # Publish run 1 then run 2, then verify checksums and rollback to run 1
            m1, s1 = _make_run_bundle(run_id="20261214T1200Z", run_time="2026-12-14T12:00:00Z", issued_at="2026-12-14T15:30:00Z", speed_offset=1.0)
            m2, s2 = _make_run_bundle(run_id="20261214T1800Z", run_time="2026-12-14T18:00:00Z", issued_at="2026-12-14T21:30:00Z", speed_offset=3.0)
            publish_run(root, m1, s1)
            publish_run(root, m2, s2)
            previous = (root / "index.json").read_bytes()
            cycle = root / "runs" / "forecast.wind.test" / "20261214T1800Z" / "manifest.json"
            original = cycle.read_bytes()
            publish_run(root, dict(m2, retrieved_at="2026-12-15T01:00:00Z"), s2)
            with self.assertRaisesRegex(ValueError, "Older forecast"):
                publish_run(root, m1, s1)
            self.assertEqual(original, cycle.read_bytes())
            self.assertEqual(previous, (root / "index.json").read_bytes())

            idx = json.loads((root / "index.json").read_text(encoding="utf-8"))
            self.assertEqual(idx["datasets"]["forecast.wind.test"]["current_run"], "20261214T1800Z")
            self.assertEqual(idx["datasets"]["forecast.wind.test"]["previous_runs"][0]["run_id"], "20261214T1200Z")
            verify_run_checksums(root / "runs" / "forecast.wind.test" / "20261214T1800Z")

            rolled = rollback_run(root, "forecast.wind.test")
            self.assertEqual(rolled["current_run"], "20261214T1200Z")
            self.assertEqual(rolled["rolled_back_from"], "20261214T1800Z")
            idx_after = json.loads((root / "index.json").read_text(encoding="utf-8"))
            self.assertEqual(idx_after["datasets"]["forecast.wind.test"]["current_run"], "20261214T1200Z")

            # Tampered file blocks rollback
            tamper_file = root / "runs" / "forecast.wind.test" / "20261214T1800Z" / "wind" / "harbor.json"
            tamper_file.write_text(tamper_file.read_text(encoding="utf-8") + " ", encoding="utf-8")
            with self.assertRaises(ValueError):
                rollback_run(root, "forecast.wind.test", "20261214T1800Z")

    def test_equal_run_retention_rejects_truncated_checksums(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "forecasts"
            ensure_empty_catalog(root)
            m2, s2 = _make_run_bundle(
                run_id="20261214T1800Z",
                run_time="2026-12-14T18:00:00Z",
                issued_at="2026-12-14T21:30:00Z",
                speed_offset=3.0,
            )
            publish_run(root, m2, s2)
            run_dir = root / "runs" / "forecast.wind.test" / "20261214T1800Z"
            cs_path = run_dir / "checksums.sha256"
            manifest_line = [
                ln for ln in cs_path.read_text(encoding="utf-8").splitlines() if ln.endswith("  manifest.json")
            ][0]
            cs_path.write_text(manifest_line + "\n", encoding="utf-8")
            (run_dir / "wind" / "harbor.json").write_text('{"corrupt": true}\n', encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "checksum coverage"):
                publish_run(root, dict(m2, retrieved_at="2026-12-15T01:00:00Z"), s2)

    def test_rollback_blocks_cross_dataset_and_absolute_traversal_atomically(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "forecasts"
            ensure_empty_catalog(root)
            m_test, s_test = _make_run_bundle(dataset="forecast.wind.test", run_id="20261214T1800Z", speed_offset=1.0)
            m_other, s_other = _make_run_bundle(dataset="forecast.wind.other", run_id="20261214T1800Z", speed_offset=5.0)
            publish_run(root, m_test, s_test)
            publish_run(root, m_other, s_other)

            ptr_path = root / "latest" / "forecast.wind.test.json"
            idx_path = root / "index.json"
            ptr_before = ptr_path.read_bytes()
            idx_before = idx_path.read_bytes()

            # Relative cross-dataset traversal must raise ValueError and leave pointer + index byte-identical
            with self.assertRaisesRegex(ValueError, "Unsafe run identifier"):
                rollback_run(root, "forecast.wind.test", "../forecast.wind.other/20261214T1800Z")
            self.assertEqual(ptr_path.read_bytes(), ptr_before)
            self.assertEqual(idx_path.read_bytes(), idx_before)

            # Absolute path traversal must raise ValueError and leave pointer + index byte-identical
            abs_target = str(root / "runs" / "forecast.wind.other" / "20261214T1800Z")
            with self.assertRaisesRegex(ValueError, "Unsafe run identifier"):
                rollback_run(root, "forecast.wind.test", abs_target)
            self.assertEqual(ptr_path.read_bytes(), ptr_before)
            self.assertEqual(idx_path.read_bytes(), idx_before)

            # Unsafe dataset identifiers must also fail closed
            for bad_ds in ("..", "../forecast.wind.other", "forecast..wind"):
                with self.assertRaisesRegex(ValueError, "Unsafe dataset identifier"):
                    rollback_run(root, bad_ds, "20261214T1800Z")
            self.assertEqual(ptr_path.read_bytes(), ptr_before)
            self.assertEqual(idx_path.read_bytes(), idx_before)

            # Symlinked target run dir must fail closed and leave pointer + index byte-identical
            sym_run = root / "runs" / "forecast.wind.test" / "20261214T1200Z"
            sym_run.symlink_to(root / "runs" / "forecast.wind.other" / "20261214T1800Z")
            with self.assertRaisesRegex(ValueError, "Symlink refused"):
                rollback_run(root, "forecast.wind.test", "20261214T1200Z")
            self.assertEqual(ptr_path.read_bytes(), ptr_before)
            self.assertEqual(idx_path.read_bytes(), idx_before)
            sym_run.unlink()

            # Copied foreign run directory under valid run_id must fail manifest identity parity check
            foreign_copy = root / "runs" / "forecast.wind.test" / "20261214T1200Z"
            import shutil

            shutil.copytree(root / "runs" / "forecast.wind.other" / "20261214T1800Z", foreign_copy)
            with self.assertRaisesRegex(ValueError, "identity mismatch"):
                rollback_run(root, "forecast.wind.test", "20261214T1200Z")
            self.assertEqual(ptr_path.read_bytes(), ptr_before)
            self.assertEqual(idx_path.read_bytes(), idx_before)

            # Subset metadata sha256 mismatch inside manifest.json must fail rollback even if checksums.sha256 matches
            m1, s1 = _make_run_bundle(dataset="forecast.wind.test", run_id="20261214T1900Z", speed_offset=2.0)
            publish_run(root, m1, s1)
            ptr_before2 = ptr_path.read_bytes()
            idx_before2 = idx_path.read_bytes()
            old_run_dir = root / "runs" / "forecast.wind.test" / "20261214T1800Z"
            man_p = old_run_dir / "manifest.json"
            man = json.loads(man_p.read_text(encoding="utf-8"))
            man["subsets"]["harbor"]["sha256"] = "0" * 64
            raw_man = (json.dumps(man, indent=2) + "\n").encode("utf-8")
            man_p.write_bytes(raw_man)
            lines = []
            for ln in (old_run_dir / "checksums.sha256").read_text(encoding="utf-8").splitlines():
                if ln.endswith("  manifest.json"):
                    lines.append(f"{hashlib.sha256(raw_man).hexdigest()}  manifest.json")
                elif ln.strip():
                    lines.append(ln)
            (old_run_dir / "checksums.sha256").write_text("\n".join(sorted(lines)) + "\n", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "sha256 mismatch"):
                rollback_run(root, "forecast.wind.test", "20261214T1800Z")
            self.assertEqual(ptr_path.read_bytes(), ptr_before2)
            self.assertEqual(idx_path.read_bytes(), idx_before2)

    def test_publish_rejects_non_forecast_data_kinds(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "forecasts"
            ensure_empty_catalog(root)
            for bad_kind in ("observation", "astronomical"):
                bad_man, bad_subs = _make_run_bundle(synthetic=False, data_kind=bad_kind)
                with self.assertRaisesRegex(ValueError, "non-forecast"):
                    publish_run(root, bad_man, bad_subs)

    def test_publish_rejects_region_traversal_mismatch_and_symlinked_dirs(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            outside = tmp_path / "outside"
            outside.mkdir()
            root = tmp_path / "forecasts"
            ensure_empty_catalog(root)

            # 1. Absolute region key raises ValueError with zero files created outside forecasts_root
            man, subs = _make_run_bundle()
            abs_key = str(outside / "abs_escaped")
            subs_abs = dict(subs)
            subs_abs[abs_key] = json.loads(json.dumps(subs["harbor"]))
            with self.assertRaisesRegex(ValueError, "Unsafe or mismatched subset region"):
                publish_run(root, man, subs_abs)
            self.assertEqual(list(outside.iterdir()), [])
            self.assertFalse((outside / "abs_escaped.json").exists())

            # 2. Relative traversal region key raises ValueError with zero files created outside forecasts_root
            subs_rel = dict(subs)
            subs_rel["../../../../../outside/rel_escaped"] = json.loads(json.dumps(subs["harbor"]))
            with self.assertRaisesRegex(ValueError, "Unsafe or mismatched subset region"):
                publish_run(root, man, subs_rel)
            self.assertEqual(list(outside.iterdir()), [])
            self.assertFalse((outside / "rel_escaped.json").exists())

            # 3. Mismatched region key vs subset["region"] raises ValueError
            subs_mis = dict(subs)
            subs_mis["cape-cod-bay"] = json.loads(json.dumps(subs["harbor"]))
            with self.assertRaisesRegex(ValueError, "Unsafe or mismatched subset region"):
                publish_run(root, man, subs_mis)

            # 4. Symlinked forecasts_root/runs fails BEFORE mkdir (zero dirs created inside external target)
            sym_root = tmp_path / "sym_forecasts"
            sym_root.mkdir()
            ext_runs = tmp_path / "ext_runs"
            ext_runs.mkdir()
            (sym_root / "runs").symlink_to(ext_runs)
            with self.assertRaises(ValueError):
                publish_run(sym_root, man, subs)
            self.assertEqual(list(ext_runs.iterdir()), [])

            # 5. Symlinked forecasts_root/latest fails BEFORE mkdir (zero dirs created inside external target)
            sym_latest_root = tmp_path / "sym_latest_forecasts"
            sym_latest_root.mkdir()
            ext_latest = tmp_path / "ext_latest"
            ext_latest.mkdir()
            (sym_latest_root / "latest").symlink_to(ext_latest)
            with self.assertRaises(ValueError):
                publish_run(sym_latest_root, man, subs)
            self.assertEqual(list(ext_latest.iterdir()), [])
            self.assertFalse((sym_latest_root / "runs").exists())


if __name__ == "__main__":
    unittest.main()
