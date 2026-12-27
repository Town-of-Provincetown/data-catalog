"""Offline tests for the Data Catalog MCP server. Each upstream answer is a small synthetic fixture."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from mcp import Client

from town_mcp import catalog, measurements, times, web
from town_mcp.server import Limit, server

UTC = timezone.utc
HEADER = "station,sensor,kind,observed_at,bar_sea_level_hpa,rain_in,wind_from_deg_true,wind_gust_kt\n"


def stamp(moment: datetime) -> str:
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


def export(rows: list[tuple]) -> bytes:
    return ("# dataset=test\n" + HEADER + "".join(
        f"harbor-weather,outdoor,{kind},{when},,{rain},{direction},{gust}\n"
        for kind, when, rain, direction, gust in rows)).encode()


class ServerTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        web.cache.clear()
        self.urls: list[str] = []
        self.answers: dict[str, bytes] = {}
        patcher = patch.object(web, "download", self.download)
        patcher.start()
        self.addCleanup(patcher.stop)

    def download(self, url: str) -> bytes:
        self.urls.append(url)
        for start, body in self.answers.items():
            if url.startswith(start):
                return body
        raise AssertionError(f"Unexpected request: {url}")

    async def ask(self, tool: str, **arguments):
        async with Client(server) as client:
            result = await client.call_tool(tool, arguments)
        text = result.content[0].text
        return text if result.is_error else json.loads(text)

    async def test_every_tool_is_read_only_and_described(self) -> None:
        async with Client(server) as client:
            tools = (await client.list_tools()).tools
        self.assertEqual(7, len(tools))
        for tool in tools:
            self.assertTrue(tool.annotations.read_only_hint, tool.name)
            self.assertTrue(tool.description, tool.name)

    async def test_history_groups_by_eastern_day_and_ignores_live_rows(self) -> None:
        self.answers[measurements.STATION] = export([
            ("archive", "2026-12-24T05:00:00Z", 0, 200, 99),   # Ends at midnight, so it belongs to December 23.
            ("archive", "2026-12-24T05:15:00Z", 0.1, 200, 20),
            ("archive", "2026-12-25T05:00:00Z", 0.2, 200, 40),
            ("current", "2026-12-24T12:00:00Z", 5, 200, 80)])
        gust = await self.ask("get_history", measurement="wind_gust", start="2026-12-24", end="2026-12-24",
                              interval="day")
        self.assertEqual(1, len(gust["rows"]))
        self.assertEqual((40, 20, 30, 2), tuple(gust["rows"][0][key] for key in ("max", "min", "mean", "readings")))
        self.assertEqual("2026-12-25T00:00-05:00", gust["rows"][0]["max_at"])
        rain = await self.ask("get_history", measurement="rain", start="2026-12-24", end="2026-12-24", interval="day")
        self.assertEqual(0.3, rain["rows"][0]["total"])

    async def test_a_long_period_is_split_below_the_silent_export_limit(self) -> None:
        self.answers[measurements.STATION] = export([])
        await self.ask("get_history", measurement="rain", start="2026-11-01", end="2026-11-30", interval="day")
        spans = []
        for url in self.urls:
            query = parse_qs(urlsplit(url).query)
            spans.append((query["start"][0], query["end"][0]))
        self.assertEqual(2, len(spans))
        self.assertEqual(spans[0][1], spans[1][0])
        self.assertEqual(("2026-11-01T04:00:00Z", "2026-12-01T05:00:00Z"), (spans[0][0], spans[1][1]))

    async def test_a_truncated_export_is_refused(self) -> None:
        row = ("archive", "2026-12-24T06:00:00Z", 0, 200, 20)
        self.answers[measurements.STATION] = export([row] * measurements.EXPORT_ROWS)
        answer = await self.ask("get_history", measurement="rain", start="2026-12-24", end="2026-12-24")
        self.assertIn("incomplete", answer)

    async def test_an_incomplete_usgs_answer_is_refused(self) -> None:
        self.answers[measurements.USGS] = json.dumps({"features": [], "links": [{"rel": "next"}]}).encode()
        answer = await self.ask("get_history", measurement="water_level", start="2018-01-04", end="2018-01-04")
        self.assertIn("incomplete", answer)

    async def test_usgs_midnight_reading_stays_in_its_own_day(self) -> None:
        def feature(when, value, series=measurements.USGS_SERIES):
            return {"properties": {"time": when, "value": value, "time_series_id": series}}
        self.answers[measurements.USGS] = json.dumps({"links": [], "features": [
            feature("2018-01-04T05:00:00+00:00", "1.0"), feature("2018-01-04T17:45:00+00:00", "9.77"),
            feature("2018-01-05T05:00:00+00:00", "4.82"), feature("2018-01-04T18:00:00+00:00", "50", "other"),
            feature("2018-01-04T19:00:00+00:00", None)]}).encode()
        answer = await self.ask("get_history", measurement="water_level", start="2018-01-04", end="2018-01-04",
                                interval="day")
        self.assertEqual([(1.0, 9.77, 2)], [(row["min"], row["max"], row["readings"]) for row in answer["rows"]])

    async def test_empty_history_says_when_the_record_begins(self) -> None:
        self.answers[measurements.STATION] = export([])
        answer = await self.ask("get_history", measurement="rain", start="2020-01-01", end="2020-01-02")
        self.assertEqual([], answer["rows"])
        self.assertIn("2026-07-15", answer["message"])

    async def test_bad_questions_get_a_useful_refusal(self) -> None:
        for arguments, words in [
            (dict(measurement="fish", start="2026-12-24", end="2026-12-24"), "wind_gust"),
            (dict(measurement="rain", start="Christmas", end="2026-12-24"), "is not a date"),
            (dict(measurement="rain", start="2026-12-24", end="2026-12-01"), "after the start"),
            (dict(measurement="rain", start="2026-01-01", end="2026-12-01"), "31 days"),
        ]:
            self.assertIn(words, await self.ask("get_history", **arguments))
        self.assertEqual([], self.urls)

    async def test_water_forecast_drops_missing_values_and_reports_expiry(self) -> None:
        now = datetime.now(UTC).replace(minute=0, second=0, microsecond=0)
        self.answers[measurements.NOAA_GAUGE] = json.dumps({"forecast": {
            "issuedTime": stamp(now - timedelta(hours=9)),
            "data": [{"validTime": stamp(now + timedelta(hours=1)), "primary": 5.6},
                     {"validTime": stamp(now + timedelta(hours=2)), "primary": -999}]}}).encode()
        answer = await self.ask("get_forecast", measurement="water_level_mllw", hours=6)
        self.assertEqual([5.6], [row["noaa"] for row in answer["forecast"]])
        self.assertTrue(answer["models"]["noaa"]["expired"])
        self.assertIn("expired", answer["message"])

    def archive(self, forecast_gust: float, corrupt: bool = False) -> None:
        subset = {"dataset": "forecast.wind.gfs", "model": "GFS", "run_time": "2026-12-24T12:00:00Z",
                  "issued_at": "2026-12-24T15:00:00Z", "expires_at": "2026-12-25T00:00:00Z", "attribution": "NOAA",
                  "limitations": [], "valid_times": ["2026-12-24T18:00:00Z"],
                  "stations": {"macmillan_pier": {"status": "available", "series": [{"wind_gust_kt": forecast_gust}]}}}
        body = json.dumps(subset).encode()
        digest = sha256(body).hexdigest()
        edition = json.dumps({
            "captured_at": "2026-12-24T16:00:00Z", "datasets": {"forecast.wind.gfs": {"run_id": "R"}},
            "files": {"runs/forecast.wind.gfs/R/wind/harbor.json": {"sha256": digest}}}).encode()
        edition_digest = sha256(edition).hexdigest()
        base = "https://forecast-history-reader-production.up.railway.app/v1"
        self.answers |= {
            f"{base}/days/2026-12-24.json": json.dumps({"editions": [
                {"sha256": edition_digest, "captured_at": "2026-12-24T16:00:00Z"},
                {"sha256": "0" * 64, "captured_at": "2026-12-24T20:00:00Z"}]}).encode(),
            f"{base}/editions/{edition_digest}": edition,
            f"{base}/objects/{digest}": body + (b" " if corrupt else b""),
            measurements.STATION: export([("archive", "2026-12-24T18:00:00Z", 0, 200, 40)])}

    async def test_a_past_forecast_uses_only_what_was_published_then(self) -> None:
        self.archive(50)
        answer = await self.ask("check_past_forecast", measurement="wind_gust", as_of="2026-12-24T12:00")
        self.assertEqual("2026-12-24T11:00-05:00", answer["published_at"])
        self.assertEqual({"hours_compared": 1, "average_miss": 10, "average_bias": 10}, answer["score"]["gfs"])
        self.assertEqual(40, answer["forecast"][0]["measured"])

    async def test_a_changed_archive_file_is_refused(self) -> None:
        self.archive(50, corrupt=True)
        answer = await self.ask("check_past_forecast", measurement="wind_gust", as_of="2026-12-24T12:00")
        self.assertIn("integrity", answer)

    async def test_restricted_files_are_never_read(self) -> None:
        blocked = [key for key, record in catalog.records().items()
                   if record["rights"]["access"] != "public" or record["status"] != "approved"]
        self.assertTrue(blocked)
        for dataset in blocked:
            self.assertIn("no public file", await self.ask("get_dataset", dataset_id=dataset, rows=1), dataset)

    async def test_every_file_offered_can_be_read(self) -> None:
        for key, record in catalog.records().items():
            if catalog._readable(record):
                self.assertTrue(catalog.describe(key, 1, "")["rows"], key)

    async def test_search_finds_newer_records_missing_from_the_frozen_index(self) -> None:
        answer = await self.ask("search_catalog", query="usgs macmillan history")
        self.assertIn("water.history-usgs-macmillan", [row["id"] for row in answer["datasets"]])

    async def test_every_measurement_names_a_catalog_record(self) -> None:
        for name, item in measurements.MEASUREMENTS.items():
            self.assertIn(item.dataset, catalog.records(), name)


class RulesTest(unittest.IsolatedAsyncioTestCase):
    def test_direction_average_crosses_north(self) -> None:
        self.assertEqual(0, measurements.mean_direction([350, 10]))
        self.assertIsNone(measurements.mean_direction([0, 180]))

    def test_a_whole_day_follows_the_clock_change(self) -> None:
        first, last = times.window("2026-11-01", "2026-11-01", 1)
        self.assertEqual(timedelta(hours=25), last - first)

    def test_newest_edition_sorts_by_number(self) -> None:
        self.assertGreater(catalog._order("2026-12-16.99"), catalog._order("2026-12-16.9"))

    async def test_the_request_ceiling_answers_429_but_health_stays_up(self) -> None:
        sent: list[int] = []

        async def app(scope, receive, send):
            await send({"type": "http.response.start", "status": 200})

        async def send(message):
            if message["type"] == "http.response.start":
                sent.append(message["status"])

        limit = Limit(app, 1)
        with patch("town_mcp.server.time.monotonic", return_value=600.0):
            for path in ("/mcp", "/mcp", "/healthz"):
                await limit({"type": "http", "path": path}, None, send)
        self.assertEqual([200, 429, 200], sent)


if __name__ == "__main__":
    unittest.main()
