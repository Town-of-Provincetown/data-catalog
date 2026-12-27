"""Read forecast runs, pier gauge readings and predicted high tides from their public sources."""

from __future__ import annotations

import csv
import io
import json
import math
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from typing import Any, Callable
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from observations.contract import format_utc, parse_utc
from products.water.usgs import USER_AGENT, USGS_SERIES_ID, build_continuous_url, parse_iso_utc

from .model import Point

NWPS_URL = "https://api.water.noaa.gov/nwps/v1/gauges/pvhm3/stageflow"
IEM_URL = "https://mesonet.agron.iastate.edu/cgi-bin/request/hml.py"
TIDES_URL = "https://api.tidesandcurrents.noaa.gov/api/prod/datagetter"

# Readings outside this range are sensor or transmission faults, not water levels.
PLAUSIBLE_FT = (-15.0, 25.0)
MAX_BYTES = 64 * 1024 * 1024
USGS_LIMIT = 10000
PAGE_ATTEMPTS = 3

Fetch = Callable[[str], bytes]


def fetch(url: str, *, attempts: int = 3, timeout: float = 60) -> bytes:
    request = Request(url, headers={"User-Agent": USER_AGENT})
    for attempt in range(attempts):
        try:
            with urlopen(request, timeout=timeout) as response:
                body = response.read(MAX_BYTES + 1)
            if len(body) > MAX_BYTES:
                raise ValueError("Provider response is too large")
            return body
        except OSError:
            if attempt == attempts - 1:
                raise
            time.sleep(2**attempt)
    raise AssertionError("unreachable")


def _level(raw: Any) -> float | None:
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return None
    return value if math.isfinite(value) and PLAUSIBLE_FT[0] < value < PLAUSIBLE_FT[1] else None


def _windows(start: datetime, end: datetime, days: int) -> list[tuple[datetime, datetime]]:
    out = []
    while start < end:
        stop = min(end, start + timedelta(days=days))
        out.append((start, stop))
        start = stop
    return out


def _json_pages(urls: list[str], key: str, get: Fetch) -> list[dict[str, Any]]:
    """Read JSON pages in order, a few at a time. A provider error can arrive as a normal response, so try again."""

    def page(url: str) -> dict[str, Any]:
        for attempt in range(PAGE_ATTEMPTS):
            try:
                doc = json.loads(get(url))
                if key in doc:
                    return doc
            except ValueError:
                pass
            if attempt < PAGE_ATTEMPTS - 1:
                time.sleep(2**attempt)
        raise ValueError(f"Provider response has no {key}")

    with ThreadPoolExecutor(4) as pool:
        return list(pool.map(page, urls))


def _minute(stamp: str) -> datetime:
    return datetime.strptime(stamp, "%Y-%m-%d %H:%M").replace(tzinfo=timezone.utc)


def current_run(get: Fetch = fetch) -> tuple[datetime, list[Point]] | None:
    """The one forecast run that NWPS publishes now."""
    block = json.loads(get(NWPS_URL)).get("forecast") or {}
    if not block.get("data"):
        return None
    if block.get("primaryName") != "Tide Height" or block.get("primaryUnits") != "ft":
        raise ValueError("NWPS forecast is not tide height in feet")
    points = [(parse_utc(row["validTime"]), _level(row.get("primary"))) for row in block["data"]]
    kept = sorted((t, v) for t, v in points if v is not None)
    return (parse_utc(block["issuedTime"]).replace(second=0, microsecond=0), kept) if kept else None


def archived_runs(start: datetime, end: datetime, get: Fetch = fetch) -> dict[datetime, list[Point]]:
    """Runs issued from start to end, from the Iowa Environmental Mesonet archive of NWS HML products."""
    runs: dict[datetime, dict[datetime, float]] = {}
    while start < end:  # The archive serves one UTC year per request.
        stop = min(end, datetime(start.year + 1, 1, 1, tzinfo=timezone.utc))
        query = {
            "station": "PVHM3", "kind": "forecasts", "tz": "UTC", "fmt": "csv",
            "sts": start.strftime("%Y-%m-%dT%H:%MZ"), "ets": stop.strftime("%Y-%m-%dT%H:%MZ"),
        }
        text = get(f"{IEM_URL}?{urlencode(query)}").decode("utf-8")
        reader = csv.DictReader(io.StringIO(text))
        if "forecast_valid[UTC]" not in (reader.fieldnames or ()):
            raise ValueError("Forecast archive returned an unexpected response")
        for row in reader:
            value = _level(row["primary_value"])
            if row["station"] == "PVHM3" and row["primaryname"] == "Tide Height" and row["primaryunits"] == "ft" and value is not None:
                # A few runs were sent twice with one issue time. The later copy wins.
                runs.setdefault(_minute(row["issued[UTC]"]), {})[_minute(row["forecast_valid[UTC]"])] = value
        start = stop
    return {issued: sorted(points.items()) for issued, points in sorted(runs.items())}


def gauge_readings(start: datetime, end: datetime, get: Fetch = fetch) -> tuple[list[Point], set[datetime]]:
    """Pier gauge readings in ft NAVD88, and the times of those that are still provisional."""
    readings: dict[datetime, float] = {}
    provisional: set[datetime] = set()
    urls = [build_continuous_url(format_utc(a), format_utc(b), limit=USGS_LIMIT) for a, b in _windows(start, end, 30)]
    for doc in _json_pages(urls, "features", get):
        if len(doc["features"]) >= USGS_LIMIT:
            raise ValueError("USGS response is incomplete")
        for feature in doc["features"]:
            p = feature["properties"]
            value = _level(p["value"])
            if p["time_series_id"] != USGS_SERIES_ID or p["approval_status"] not in ("Approved", "Provisional") or value is None:
                continue
            at = parse_iso_utc(p["time"])
            readings[at] = value
            if p["approval_status"] == "Provisional":
                provisional.add(at)
    return sorted(readings.items()), provisional


def predicted_highs(start: datetime, end: datetime, get: Fetch = fetch) -> list[Point]:
    """Astronomical high tides in ft MLLW for station 8446121."""
    urls = [
        f"{TIDES_URL}?" + urlencode({
            "product": "predictions", "application": "ptown-harbor-tools", "station": "8446121", "datum": "MLLW",
            "units": "english", "time_zone": "gmt", "format": "json", "interval": "hilo",
            "begin_date": f"{a:%Y%m%d}", "end_date": f"{b:%Y%m%d}",
        })
        for a, b in _windows(start, end, 180)
    ]
    rows = [row for doc in _json_pages(urls, "predictions", get) for row in doc["predictions"]]
    highs = {_minute(row["t"]): float(row["v"]) for row in rows if row["type"] == "H"}
    return sorted((at, ft) for at, ft in highs.items() if start <= at < end)
