"""Reference coordinate, vertical datum, time, DST, wind, and unit tests (#5)."""

from __future__ import annotations

import json
import math
import unittest
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from pyproj import CRS, Transformer

ROOT = Path(__file__).resolve().parents[2]
REF_DIR = ROOT / "standards" / "reference"

NY_TZ = ZoneInfo("America/New_York")
UTC_TZ = ZoneInfo("UTC")

US_SURVEY_FT_TO_M = 1200.0 / 3937.0
M_TO_US_SURVEY_FT = 3937.0 / 1200.0
INTL_FT_TO_M = 0.3048
MACMILLAN_M_TO_FT = 3.280839895

E0 = 1013485.78
N0 = 2846356.57
S0 = 291.05
AZ_DEG = 129.2025
AZ_RAD = math.radians(AZ_DEG)

FORBIDDEN_VERTICAL_TOKENS = {"", "unknown", "pending", "tbd", "n/a", "unverified", "none"}


def town_to_sp(x: float, z: float) -> tuple[float, float]:
    return E0 + x, N0 - z


def sp_to_town(e: float, n: float) -> tuple[float, float]:
    return e - E0, -(n - N0)


def town_to_pier(x: float, z: float) -> tuple[float, float]:
    c, s = math.cos(AZ_RAD), math.sin(AZ_RAD)
    return -x * c - z * s, S0 + x * s - z * c


def pier_to_town(xp: float, zp: float) -> tuple[float, float]:
    c, s = math.cos(AZ_RAD), math.sin(AZ_RAD)
    dz = zp - S0
    return -xp * c + dz * s, -xp * s - dz * c


def validate_vertical_spec(
    spec: dict[str, str],
    expected_units: str | None = None,
    expected_positive: str | None = None,
) -> tuple[str, str, str, str]:
    required = ("datum", "epoch", "units", "positive")
    if any(k not in spec for k in required):
        raise ValueError("incomplete vertical datum specification")
    for k in required:
        if spec[k].strip().lower() in FORBIDDEN_VERTICAL_TOKENS:
            raise ValueError(f"unresolved vertical {k}: {spec[k]!r}")
    if spec["datum"] not in ("NAVD88", "MLLW", "MLW"):
        raise ValueError(f"unknown vertical datum: {spec['datum']!r}")
    if spec["units"] not in ("ft", "m"):
        raise ValueError(f"unsupported vertical units: {spec['units']!r}")
    if spec["positive"] not in ("up", "down"):
        raise ValueError(f"invalid vertical positive direction: {spec['positive']!r}")
    if expected_units is not None and spec["units"] != expected_units:
        raise ValueError(f"vertical unit mismatch: expected {expected_units!r}, got {spec['units']!r}")
    if expected_positive is not None and spec["positive"] != expected_positive:
        raise ValueError(f"vertical sign mismatch: expected {expected_positive!r}, got {spec['positive']!r}")
    return spec["datum"], spec["epoch"], spec["units"], spec["positive"]


def convert_vertical_offset(
    value_ft: float,
    offset_ft: float,
    *,
    scope: str,
    town_wide: bool = False,
    station_verified: bool = False,
) -> float:
    if town_wide or not station_verified or scope != "macmillan_local_assumption":
        raise ValueError(
            f"unverified local offset ({offset_ft} ft) cannot be applied town-wide or without station verification"
        )
    return value_ft + offset_ft


def parse_utc_timestamp(ts: str) -> datetime:
    if not ts.endswith("Z"):
        raise ValueError(f"catalog timestamp must be UTC ending in 'Z': {ts!r}")
    dt = datetime.fromisoformat(ts)
    if dt.tzinfo is None or dt.utcoffset() != timezone.utc.utcoffset(None):
        raise ValueError(f"timestamp is not UTC: {ts!r}")
    return dt


def parse_local_ny_timestamp(ts: str, *, fold: int | None = None) -> datetime:
    dt = datetime.fromisoformat(ts)
    if dt.tzinfo is None:
        if fold is None:
            raise ValueError(f"ambiguous or naive local timestamp requires explicit offset or fold: {ts!r}")
        dt_0 = dt.replace(tzinfo=NY_TZ, fold=0)
        dt_1 = dt.replace(tzinfo=NY_TZ, fold=1)
        # Detect nonexistent spring-forward wall time (round-trip through UTC changes wall clock)
        if dt_0.astimezone(UTC_TZ).astimezone(NY_TZ).replace(tzinfo=None) != dt.replace(tzinfo=None):
            raise ValueError(f"nonexistent America/New_York wall time: {ts!r}")
        if dt_0.utcoffset() != dt_1.utcoffset() and fold not in (0, 1):
            raise ValueError(f"ambiguous America/New_York fall-back time requires fold 0 or 1: {ts!r}")
        return dt.replace(tzinfo=NY_TZ, fold=fold)
    return dt.astimezone(NY_TZ)


def validate_time_ordering(times: dict[str, str], meaning: str) -> None:
    parsed = {k: parse_utc_timestamp(v) for k, v in times.items()}
    if meaning == "observation" and "observed_at" not in parsed:
        raise ValueError("observation requires observed_at")
    if meaning == "forecast":
        for req in ("run_at", "issued_at", "valid_from", "valid_to"):
            if req not in parsed:
                raise ValueError(f"forecast requires {req}")
    if "run_at" in parsed and "issued_at" in parsed and parsed["run_at"] > parsed["issued_at"]:
        raise ValueError("run_at must be <= issued_at")
    if "valid_from" in parsed and "valid_to" in parsed and parsed["valid_from"] > parsed["valid_to"]:
        raise ValueError("valid_from must be <= valid_to")
    if "issued_at" in parsed and "retrieved_at" in parsed and parsed["issued_at"] > parsed["retrieved_at"]:
        raise ValueError("issued_at must be <= retrieved_at")
    if "observed_at" in parsed and "retrieved_at" in parsed and parsed["observed_at"] > parsed["retrieved_at"]:
        raise ValueError("observed_at must be <= retrieved_at")
    if "retrieved_at" in parsed and "checked_at" in parsed and parsed["checked_at"] < parsed["retrieved_at"]:
        raise ValueError("checked_at must be >= retrieved_at")


def wind_from_to_particle_deg(wind_from_deg: float, *, convention: str = "meteorological_from") -> float:
    if convention != "meteorological_from":
        raise ValueError(f"unsupported wind direction convention: {convention!r}; expected meteorological_from")
    return (wind_from_deg + 180.0) % 360.0


def wind_from_to_town_xz_unit(wind_from_deg: float) -> tuple[float, float]:
    rad = math.radians(wind_from_deg)
    return -math.sin(rad), math.cos(rad)


def convert_speed(value: float, from_unit: str, to_unit: str) -> float:
    if from_unit == to_unit:
        return value
    knots_to_ms = 1852.0 / 3600.0
    if from_unit == "kn" and to_unit == "m/s":
        return value * knots_to_ms
    if from_unit == "m/s" and to_unit == "kn":
        return value / knots_to_ms
    raise ValueError(f"unsupported speed unit conversion: {from_unit!r} -> {to_unit!r}")


class ReferenceStandardsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.crs_doc = json.loads((REF_DIR / "crs-and-datums.json").read_text(encoding="utf-8"))
        cls.time_doc = json.loads((REF_DIR / "time-and-units.json").read_text(encoding="utf-8"))
        cls.cp_doc = json.loads((REF_DIR / "control-points.json").read_text(encoding="utf-8"))

        cls.tr_4326_to_26986 = Transformer.from_crs("EPSG:4326", "EPSG:26986", always_xy=True)
        cls.tr_26986_to_4326 = Transformer.from_crs("EPSG:26986", "EPSG:4326", always_xy=True)
        cls.tr_26986_to_2249 = Transformer.from_crs("EPSG:26986", "EPSG:2249", always_xy=True)
        cls.tr_2249_to_26986 = Transformer.from_crs("EPSG:2249", "EPSG:26986", always_xy=True)
        cls.tr_2249_to_4326 = Transformer.from_crs("EPSG:2249", "EPSG:4326", always_xy=True)
        cls.tr_4326_to_2249 = Transformer.from_crs("EPSG:4326", "EPSG:2249", always_xy=True)

    def test_reference_docs_present_and_consistent(self) -> None:
        self.assertTrue((REF_DIR / "README.md").is_file())
        self.assertEqual(self.crs_doc["schema_version"], 1)
        self.assertEqual(self.time_doc["schema_version"], 1)
        self.assertEqual(self.cp_doc["schema_version"], 1)
        self.assertEqual(self.crs_doc["local_frames"]["macmillan_town_world"]["E0_ftus"], E0)
        self.assertEqual(self.crs_doc["local_frames"]["macmillan_town_world"]["N0_ftus"], N0)
        self.assertEqual(self.crs_doc["local_frames"]["macmillan_pier_local"]["S0_ft"], S0)
        self.assertEqual(self.crs_doc["local_frames"]["macmillan_pier_local"]["AZ_DEG"], AZ_DEG)

    def test_pyproj_crs_units_match_standards(self) -> None:
        for epsg_code, spec in self.crs_doc["horizontal_crs"].items():
            epsg_num = int(epsg_code.split(":")[1])
            crs = CRS.from_epsg(epsg_num)
            self.assertEqual(crs.axis_info[0].unit_name, spec["unit_name"])
            if "meters_per_unit" in spec:
                self.assertAlmostEqual(crs.axis_info[0].unit_conversion_factor, spec["meters_per_unit"], places=12)

    def test_control_points_round_trip_all_frames(self) -> None:
        tol = self.cp_doc["tolerances"]
        west, south, east, north = self.cp_doc["bbox_wgs84"]
        points = self.cp_doc["control_points"]
        self.assertGreaterEqual(len(points), 5)

        for pt in points:
            with self.subTest(point=pt["id"]):
                e_ref, n_ref = pt["epsg2249_ftus"]
                em_ref, nm_ref = pt["epsg26986_m"]
                lon_ref, lat_ref = pt["epsg4326_lonlat"]
                tx_ref, tz_ref = pt["macmillan_town_xz_ft"]
                xp_ref, zp_ref = pt["macmillan_pier_xz_ft"]

                # WGS84 bbox containment ([west, south, east, north])
                self.assertTrue(west <= lon_ref <= east, f"{pt['id']} lon outside bbox")
                self.assertTrue(south <= lat_ref <= north, f"{pt['id']} lat outside bbox")

                # EPSG:2249 <-> EPSG:26986 (pyproj round-trip and US survey foot 1200/3937 factor;
                # note EPSG:2249 defines false easting as 656166.667 ftUS vs 200000 m = 656166.666667 ftUS,
                # a constant 0.0001016 m / 0.0003333 ftUS offset in easting).
                em, nm = self.tr_2249_to_26986.transform(e_ref, n_ref)
                self.assertAlmostEqual(em, em_ref, delta=tol["epsg26986_m"])
                self.assertAlmostEqual(nm, nm_ref, delta=tol["epsg26986_m"])
                self.assertAlmostEqual(em, e_ref * US_SURVEY_FT_TO_M, delta=2e-4)
                self.assertAlmostEqual(nm, n_ref * US_SURVEY_FT_TO_M, delta=1e-6)

                e_rt, n_rt = self.tr_26986_to_2249.transform(em, nm)
                self.assertAlmostEqual(e_rt, e_ref, delta=tol["epsg2249_ftus"])
                self.assertAlmostEqual(n_rt, n_ref, delta=tol["epsg2249_ftus"])

                # EPSG:2249 <-> EPSG:4326
                lon, lat = self.tr_2249_to_4326.transform(e_ref, n_ref)
                self.assertAlmostEqual(lon, lon_ref, delta=tol["epsg4326_deg"])
                self.assertAlmostEqual(lat, lat_ref, delta=tol["epsg4326_deg"])
                e_4326_rt, n_4326_rt = self.tr_4326_to_2249.transform(lon, lat)
                self.assertAlmostEqual(e_4326_rt, e_ref, delta=tol["epsg2249_ftus"])
                self.assertAlmostEqual(n_4326_rt, n_ref, delta=tol["epsg2249_ftus"])

                # EPSG:26986 <-> EPSG:4326
                lon_m, lat_m = self.tr_26986_to_4326.transform(em, nm)
                self.assertAlmostEqual(lon_m, lon_ref, delta=tol["epsg4326_deg"])
                self.assertAlmostEqual(lat_m, lat_ref, delta=tol["epsg4326_deg"])
                em_rt, nm_rt = self.tr_4326_to_26986.transform(lon_m, lat_m)
                self.assertAlmostEqual(em_rt, em_ref, delta=tol["epsg26986_m"])
                self.assertAlmostEqual(nm_rt, nm_ref, delta=tol["epsg26986_m"])

                # EPSG:2249 <-> MacMillan Town World (X, Z)
                tx, tz = sp_to_town(e_ref, n_ref)
                self.assertAlmostEqual(tx, tx_ref, delta=tol["macmillan_town_xz_ft"])
                self.assertAlmostEqual(tz, tz_ref, delta=tol["macmillan_town_xz_ft"])
                e_sp_rt, n_sp_rt = town_to_sp(tx, tz)
                self.assertAlmostEqual(e_sp_rt, e_ref, delta=tol["epsg2249_ftus"])
                self.assertAlmostEqual(n_sp_rt, n_ref, delta=tol["epsg2249_ftus"])

                # MacMillan Town World (X, Z) <-> MacMillan Pier Local (xp, zp)
                xp, zp = town_to_pier(tx, tz)
                self.assertAlmostEqual(xp, xp_ref, delta=tol["macmillan_pier_xz_ft"])
                self.assertAlmostEqual(zp, zp_ref, delta=tol["macmillan_pier_xz_ft"])
                tx_rt, tz_rt = pier_to_town(xp, zp)
                self.assertAlmostEqual(tx_rt, tx_ref, delta=tol["macmillan_town_xz_ft"])
                self.assertAlmostEqual(tz_rt, tz_ref, delta=tol["macmillan_town_xz_ft"])

    def test_us_survey_foot_vs_international_foot_discrepancy_detection(self) -> None:
        # MacMillan origin in EPSG:26986 metres
        e0_m, n0_m = self.tr_2249_to_26986.transform(E0, N0)

        # Correct EPSG:2249 conversion uses US survey foot (3937/1200); pyproj inverse is exact,
        # while pure scalar multiplication differs by 0.000333 ftUS from EPSG:2249's 656166.667 false easting.
        e0_us = e0_m * M_TO_US_SURVEY_FT
        n0_us = n0_m * M_TO_US_SURVEY_FT
        self.assertAlmostEqual(e0_us, E0, delta=5e-4)
        self.assertAlmostEqual(n0_us, N0, delta=1e-6)

        # Erroneous horizontal use of MacMillan M_TO_FT = 3.280839895 (international foot)
        e0_intl = e0_m * MACMILLAN_M_TO_FT
        n0_intl = n0_m * MACMILLAN_M_TO_FT
        de = e0_intl - e0_us
        dn = n0_intl - n0_us
        shift = math.hypot(de, dn)

        doc_origin = self.crs_doc["foot_discrepancy"]["at_macmillan_origin"]
        self.assertAlmostEqual(de, doc_origin["easting_discrepancy_ft"], delta=1e-3)
        self.assertAlmostEqual(dn, doc_origin["northing_discrepancy_ft"], delta=1e-3)
        self.assertAlmostEqual(shift, doc_origin["total_horizontal_shift_ft"], delta=1e-3)
        self.assertGreater(de, 2.0)
        self.assertGreater(dn, 5.6)
        self.assertGreater(shift, 6.0)

        # Confirm CRS unit guard rejects mixing international foot into EPSG:2249
        crs_2249 = CRS.from_epsg(2249)
        self.assertNotEqual(crs_2249.axis_info[0].unit_name, "foot")
        self.assertEqual(crs_2249.axis_info[0].unit_name, "US survey foot")

    def test_vertical_datum_positive_and_negative_cases(self) -> None:
        # Valid specs
        self.assertEqual(
            validate_vertical_spec({"datum": "NAVD88", "epoch": "NAVD88", "units": "ft", "positive": "up"}, "ft", "up"),
            ("NAVD88", "NAVD88", "ft", "up"),
        )
        self.assertEqual(
            validate_vertical_spec({"datum": "MLLW", "epoch": "1983-2001", "units": "ft", "positive": "up"}, "ft", "up"),
            ("MLLW", "1983-2001", "ft", "up"),
        )

        # Negative: unknown datum / unresolved epoch
        for bad in ("unknown", "pending", "", "NOAA_LOCAL"):
            with self.subTest(bad_datum=bad):
                with self.assertRaises(ValueError):
                    validate_vertical_spec({"datum": bad, "epoch": "1983-2001", "units": "ft", "positive": "up"})

        # Negative: wrong sign (elevation up vs bathymetric depth down)
        with self.assertRaisesRegex(ValueError, "sign mismatch"):
            validate_vertical_spec(
                {"datum": "NAVD88", "epoch": "NAVD88", "units": "ft", "positive": "down"},
                expected_units="ft",
                expected_positive="up",
            )

        # Negative: unit mismatch (ft vs m)
        with self.assertRaisesRegex(ValueError, "unit mismatch"):
            validate_vertical_spec(
                {"datum": "NAVD88", "epoch": "NAVD88", "units": "m", "positive": "up"},
                expected_units="ft",
                expected_positive="up",
            )

    def test_unverified_local_offsets_quarantined(self) -> None:
        offsets = {item["id"]: item for item in self.crs_doc["unverified_local_offsets"]}
        self.assertIn("macmillan_navd88_in_mlw", offsets)
        self.assertIn("wind_and_tide_navd88_to_mllw", offsets)
        self.assertFalse(offsets["macmillan_navd88_in_mlw"]["verified_for_town_wide_use"])
        self.assertFalse(offsets["wind_and_tide_navd88_to_mllw"]["verified_for_town_wide_use"])
        self.assertEqual(offsets["macmillan_navd88_in_mlw"]["offset_ft"], 4.95)
        self.assertEqual(offsets["wind_and_tide_navd88_to_mllw"]["offset_ft"], 5.28)

        # Allowed only when explicitly scoped as local assumption with verification flag in fixture harness
        self.assertAlmostEqual(
            convert_vertical_offset(10.0, 4.95, scope="macmillan_local_assumption", town_wide=False, station_verified=True),
            14.95,
        )
        # Negative: town-wide application rejected
        for offset_val in (4.95, 5.28):
            with self.subTest(offset=offset_val):
                with self.assertRaisesRegex(ValueError, "unverified local offset"):
                    convert_vertical_offset(10.0, offset_val, scope="town_wide", town_wide=True, station_verified=False)

    def test_dst_spring_forward_and_fall_back_transitions(self) -> None:
        dst = self.time_doc["time"]["dst_transitions"]

        # Spring forward: 06:59Z -> 01:59 EST (-05:00); 07:00Z -> 03:00 EDT (-04:00)
        sf_before_utc = parse_utc_timestamp(dst["spring_forward"]["utc_before"])
        sf_after_utc = parse_utc_timestamp(dst["spring_forward"]["utc_after"])
        self.assertEqual(sf_before_utc.astimezone(NY_TZ).isoformat(), dst["spring_forward"]["local_before"])
        self.assertEqual(sf_after_utc.astimezone(NY_TZ).isoformat(), dst["spring_forward"]["local_after"])
        self.assertEqual((sf_after_utc - sf_before_utc).total_seconds(), 60.0)

        # Fall back: 05:30Z -> 01:30-04:00 (fold=0); 06:30Z -> 01:30-05:00 (fold=1)
        fb_first_utc = parse_utc_timestamp(dst["fall_back"]["utc_first_0130"])
        fb_second_utc = parse_utc_timestamp(dst["fall_back"]["utc_second_0130"])
        fb_first_ny = fb_first_utc.astimezone(NY_TZ)
        fb_second_ny = fb_second_utc.astimezone(NY_TZ)
        self.assertEqual(fb_first_ny.isoformat(), dst["fall_back"]["local_first_0130"])
        self.assertEqual(fb_second_ny.isoformat(), dst["fall_back"]["local_second_0130"])
        self.assertEqual(fb_first_ny.fold, 0)
        self.assertEqual(fb_second_ny.fold, 1)
        self.assertEqual((fb_second_utc - fb_first_utc).total_seconds(), 3600.0)

        # Explicit fold round-trip back to distinct UTC instants
        self.assertEqual(parse_local_ny_timestamp(dst["fall_back"]["ambiguous_local_wall_time"], fold=0).astimezone(UTC_TZ), fb_first_utc)
        self.assertEqual(parse_local_ny_timestamp(dst["fall_back"]["ambiguous_local_wall_time"], fold=1).astimezone(UTC_TZ), fb_second_utc)

        # Negative: naive ambiguous fall-back 01:30 without offset or fold rejected
        with self.assertRaisesRegex(ValueError, "ambiguous or naive"):
            parse_local_ny_timestamp(dst["fall_back"]["ambiguous_local_wall_time"])

        # Negative: nonexistent spring-forward 02:30 rejected
        with self.assertRaisesRegex(ValueError, "nonexistent"):
            parse_local_ny_timestamp(dst["spring_forward"]["nonexistent_local_wall_time"], fold=0)

        # Negative: non-UTC catalog timestamps rejected
        with self.assertRaisesRegex(ValueError, "UTC"):
            parse_utc_timestamp("2026-11-01T01:30:00-04:00")
        with self.assertRaisesRegex(ValueError, "UTC"):
            parse_utc_timestamp("2026-11-01T01:30:00")

    def test_timestamp_role_ordering_invariants(self) -> None:
        validate_time_ordering(
            {
                "run_at": "2026-12-14T12:00:00Z",
                "issued_at": "2026-12-14T12:15:00Z",
                "valid_from": "2026-12-14T12:00:00Z",
                "valid_to": "2026-12-16T12:00:00Z",
                "retrieved_at": "2026-12-14T12:20:00Z",
                "checked_at": "2026-12-14T12:25:00Z",
            },
            meaning="forecast",
        )
        with self.assertRaisesRegex(ValueError, "run_at"):
            validate_time_ordering(
                {
                    "run_at": "2026-12-14T13:00:00Z",
                    "issued_at": "2026-12-14T12:00:00Z",
                    "valid_from": "2026-12-14T12:00:00Z",
                    "valid_to": "2026-12-15T12:00:00Z",
                },
                meaning="forecast",
            )
        with self.assertRaisesRegex(ValueError, "observed_at"):
            validate_time_ordering(
                {
                    "observed_at": "2026-12-14T12:30:00Z",
                    "retrieved_at": "2026-12-14T12:20:00Z",
                },
                meaning="observation",
            )

    def test_wind_direction_and_speed_units(self) -> None:
        for case in self.time_doc["wind"]["cardinal_examples"]:
            with self.subTest(wind=case["name"]):
                travel = wind_from_to_particle_deg(case["wind_from_deg"])
                self.assertAlmostEqual(travel, case["particle_travel_deg"], delta=1e-9)
                dx, dz = wind_from_to_town_xz_unit(case["wind_from_deg"])
                self.assertAlmostEqual(dx, case["dx"], delta=1e-9)
                self.assertAlmostEqual(dz, case["dz"], delta=1e-9)

        # Negative: treating particle-travel direction as meteorological wind-from is rejected
        with self.assertRaisesRegex(ValueError, "meteorological_from"):
            wind_from_to_particle_deg(180.0, convention="particle_travel")

        # Speed conversions: knots <-> m/s
        ms = convert_speed(20.0, "kn", "m/s")
        self.assertAlmostEqual(ms, 20.0 * 1852.0 / 3600.0, delta=1e-12)
        self.assertAlmostEqual(convert_speed(ms, "m/s", "kn"), 20.0, delta=1e-12)
        self.assertNotAlmostEqual(ms, 20.0, delta=1.0)
        with self.assertRaisesRegex(ValueError, "unsupported speed unit"):
            convert_speed(20.0, "mph", "m/s")


if __name__ == "__main__":
    unittest.main()
