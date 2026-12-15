"""Offline tests for the USGS MacMillan Pier gauge importer (#141)."""

from __future__ import annotations

import json
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from observations.contract import validate_observation
from products.water.usgs import (
    USGS_DATUM,
    USGS_PARAM_CODE,
    USGS_SERIES_ID,
    USGS_SITE_ID,
    USGS_STATISTIC_ID,
    USGS_UNIT,
    SqliteObservationArchive,
    check_observation_stale,
    fetch_usgs_window,
    parse_usgs_feature,
    parse_usgs_response,
)

ROOT = Path(__file__).resolve().parents[2]


def _make_feature(
    *,
    time_iso: str,
    value: str | None = "1.23",
    site: str = USGS_SITE_ID,
    series: str = USGS_SERIES_ID,
    param: str = USGS_PARAM_CODE,
    stat: str = USGS_STATISTIC_ID,
    unit: str = USGS_UNIT,
    approval: str = "Provisional",
    qualifier: str | None = None,
    last_modified: str = "2026-12-15T05:30:00+00:00",
    synthetic: bool | None = None,
) -> dict:
    props = {
        "time_series_id": series,
        "monitoring_location_id": site,
        "parameter_code": param,
        "statistic_id": stat,
        "time": time_iso,
        "value": value,
        "unit_of_measure": unit,
        "approval_status": approval,
        "qualifier": qualifier,
        "last_modified": last_modified,
    }
    if synthetic is not None:
        props["synthetic"] = synthetic
    return {
        "type": "Feature",
        "id": f"id-{time_iso}",
        "geometry": {"type": "Point", "coordinates": [-70.18222222222222, 42.04972222222222]},
        "properties": props,
    }


class UsgsImporterTests(unittest.TestCase):
    def test_valid_zero_negative_and_contract_validation(self) -> None:
        for val_str, expected in (("0.00", 0.0), ("-4.82", -4.82), ("9.77", 9.77)):
            feat = _make_feature(time_iso="2018-01-04T15:00:00+00:00", value=val_str, approval="Approved")
            row = parse_usgs_feature(feat, retrieved_at="2026-12-15T05:40:00Z")
            validate_observation(row, allow_synthetic=False, expected_units={"gage_height_ft_navd88": "ft"})
            self.assertEqual(row["values"]["gage_height_ft_navd88"], expected)
            self.assertEqual(row["vertical_reference"]["datum"], USGS_DATUM)
            self.assertEqual(row["quality"], "approved")

    def test_rejections_wrong_station_unit_simulation_and_incomplete(self) -> None:
        ret = "2026-12-15T05:40:00Z"
        with self.assertRaisesRegex(ValueError, "monitoring_location_id"):
            parse_usgs_feature(_make_feature(time_iso="2026-12-15T05:00:00Z", site="USGS-0000000"), retrieved_at=ret)
        with self.assertRaisesRegex(ValueError, "unit_of_measure"):
            parse_usgs_feature(_make_feature(time_iso="2026-12-15T05:00:00Z", unit="m"), retrieved_at=ret)
        with self.assertRaisesRegex(ValueError, "Simulated"):
            parse_usgs_feature(_make_feature(time_iso="2026-12-15T05:00:00Z", synthetic=True), retrieved_at=ret)
        with self.assertRaisesRegex(ValueError, "Incomplete"):
            parse_usgs_response({"type": "FeatureCollection", "numberReturned": 2, "features": []}, retrieved_at=ret)
        with self.assertRaises(ValueError):
            parse_usgs_feature(_make_feature(time_iso="2026-12-15T05:00:00"), retrieved_at=ret)

    def test_pagination_rate_limit_retry_and_stale_check(self) -> None:
        calls = {"n": 0}
        sleeps: list[float] = []

        def fake_fetch(url: str, _timeout: int):
            calls["n"] += 1
            if calls["n"] == 1:
                return 429, {"Retry-After": "1"}, b""
            if "cursor=page2" in url:
                body = {
                    "type": "FeatureCollection",
                    "numberReturned": 1,
                    "features": [_make_feature(time_iso="2026-11-01T06:00:00+00:00", value="-0.39")],
                    "links": [],
                }
                return 200, {}, json.dumps(body).encode("utf-8")
            body = {
                "type": "FeatureCollection",
                "numberReturned": 1,
                "features": [_make_feature(time_iso="2026-11-01T05:00:00+00:00", value="0.00")],
                "links": [{"rel": "next", "href": "https://api.waterdata.usgs.gov/ogcapi/v1/collections/continuous/items?cursor=page2"}],
            }
            return 200, {}, json.dumps(body).encode("utf-8")

        res = fetch_usgs_window(
            "2026-11-01T05:00:00Z",
            "2026-11-01T06:00:00Z",
            fetcher=fake_fetch,
            sleep_fn=sleeps.append,
            now_fn=lambda: datetime(2026, 11, 1, 6, 5, tzinfo=timezone.utc),
        )
        self.assertEqual(res["pages"], 2)
        self.assertEqual(len(res["rows"]), 2)
        self.assertEqual(sleeps, [1.0])

        # Verify DST fall-back repeated hour distinct UTC instants
        ny = ZoneInfo("America/New_York")
        t1 = datetime.fromisoformat(res["rows"][0]["observed_at"].replace("Z", "+00:00")).astimezone(ny)
        t2 = datetime.fromisoformat(res["rows"][1]["observed_at"].replace("Z", "+00:00")).astimezone(ny)
        self.assertEqual((t1.hour, t2.hour), (1, 1))
        self.assertNotEqual(t1.utcoffset(), t2.utcoffset())

        # Stale check > 20 minutes after observation even on HTTP 200
        stale = check_observation_stale(res["rows"][0], now_utc=datetime(2026, 11, 1, 5, 25, tzinfo=timezone.utc))
        self.assertTrue(stale["stale"])
        self.assertEqual(stale["status"], "stale")

    def test_overlapping_sqlite_archive_duplicates_corrections_and_restart(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            arch = SqliteObservationArchive(Path(tmp) / "usgs-verify.sqlite")
            try:
                r1 = parse_usgs_feature(
                    _make_feature(time_iso="2026-11-01T05:00:00+00:00", value="0.00", last_modified="2026-11-01T05:02:00+00:00"),
                    retrieved_at="2026-11-01T05:04:00Z",
                )
                r2 = parse_usgs_feature(
                    _make_feature(time_iso="2026-11-01T06:00:00+00:00", value="-0.42", last_modified="2026-11-01T06:02:00+00:00"),
                    retrieved_at="2026-11-01T06:04:00Z",
                )
                self.assertEqual(arch.upsert_rows([r1, r2]), {"inserted": 2, "revised": 0, "unchanged": 0})

                # Overlapping duplicate delivery
                self.assertEqual(arch.upsert_rows([r1, r2]), {"inserted": 0, "revised": 0, "unchanged": 2})

                # Newer approved correction updates row; stale older revision ignored
                r2_corr = parse_usgs_feature(
                    _make_feature(time_iso="2026-11-01T06:00:00+00:00", value="-0.39", approval="Approved", last_modified="2026-11-15T12:00:00+00:00"),
                    retrieved_at="2026-11-15T12:05:00Z",
                )
                self.assertEqual(arch.upsert_rows([r2_corr]), {"inserted": 0, "revised": 1, "unchanged": 0})
                self.assertEqual(arch.upsert_rows([r2]), {"inserted": 0, "revised": 0, "unchanged": 1})

                arch.save_checkpoint("backfill-2026-11", "2026-11-01T06:00:00Z", 2, "2026-11-15T12:05:00Z")
                self.assertEqual(arch.get_checkpoint("backfill-2026-11"), "2026-11-01T06:00:00Z")
                self.assertEqual(arch.count_rows(), 2)
                self.assertEqual(
                    arch.read_range("2026-11-01T04:59:59Z", "2026-11-01T06:00:00Z"),
                    [("2026-11-01T05:00:00Z", 0.0, "Provisional"), ("2026-11-01T06:00:00Z", -0.39, "Approved")],
                )
            finally:
                arch.close()

    def test_candidate_catalog_records_present_and_metadata_only(self) -> None:
        for rec_id in ("water.station-usgs-macmillan", "water.observed-usgs-macmillan"):
            path = ROOT / "products" / "water" / "records" / rec_id / "2026-12-15.1.json"
            self.assertTrue(path.is_file(), f"Missing {path}")
            rec = json.loads(path.read_text(encoding="utf-8"))
            self.assertEqual(rec["status"], "candidate")
            self.assertEqual(rec["distribution"]["kind"], "metadata")
            self.assertEqual(rec["spatial"]["vertical"]["datum"], "NAVD88")


if __name__ == "__main__":
    unittest.main()
