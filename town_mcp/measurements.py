"""What was measured: one table of names, and one reader for each source."""
from __future__ import annotations

import csv
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import io
import json
from math import atan2, cos, degrees, radians, sin
from statistics import fmean
from typing import Iterable
from urllib.parse import urlencode

from mcp.server.mcpserver.exceptions import ToolError

from . import times, web

STATION = "https://observations-api-production.up.railway.app/v1/environment/stations/harbor-weather"
NOAA_GAUGE = "https://api.water.noaa.gov/nwps/v1/gauges/pvhm3/stageflow"
USGS = "https://api.waterdata.usgs.gov/ogcapi/v1/collections/continuous/items"
USGS_SERIES = "5a8911f1ef0b473dbbb3e5f0ea5618b5"
# The export stops at 5,000 rows without saying so. At 192 rows a day, 20 days stays below that.
EXPORT_DAYS = 20
EXPORT_ROWS = 5000

Points = list[tuple[datetime, float]]


@dataclass(frozen=True)
class Measurement:
    title: str
    unit: str
    dataset: str
    source: str
    begins: str
    column: str = ""
    combine: str = "mean"
    note: str = ""


TOWN = "Town of Provincetown via Davis WeatherLink"
_station = dict(dataset="weather.history-harbor", source=TOWN, begins="2026-07-15")
MEASUREMENTS: dict[str, Measurement] = {
    "wind_speed": Measurement("Wind speed at the harbor station", "kn", column="wind_speed_kt", **_station),
    "wind_gust": Measurement("Wind gust at the harbor station", "kn", column="wind_gust_kt",
                             note="Use the max value for the strongest gust.", **_station),
    "wind_direction": Measurement("Direction the wind blows from", "degrees true", column="wind_from_deg_true",
                                  combine="direction", **_station),
    "air_temperature": Measurement("Air temperature", "degF", column="temp_f", **_station),
    "dew_point": Measurement("Dew point", "degF", column="dew_point_f", **_station),
    "humidity": Measurement("Relative humidity", "percent", column="rh_pct", **_station),
    "rain": Measurement("Rainfall", "in", column="rain_in", combine="sum", **_station),
    "pressure": Measurement(
        "Barometric pressure", "hPa", column="bar_sea_level_hpa",
        note="The station elevation is set to zero, so this equals the pressure at the sensor.",
        **{**_station, "begins": "2026-06-07"}),
    "water_level": Measurement(
        "Measured water level at MacMillan Pier, USGS gauge", "ft NAVD88", "water.history-usgs-macmillan",
        "U.S. Geological Survey, station USGS-420259070105600", "2014-12-31",
        note="Recent values are provisional. Do not mix with MLLW levels."),
    "water_level_mllw": Measurement(
        "Measured water level at Provincetown Harbor, NOAA gauge PVHM3", "ft MLLW", "water.observed",
        "NOAA National Water Prediction Service, gauge PVHM3", "about the last 30 days",
        note="Matches the datum of the tide predictions and the NOAA water level forecast. "
             "Use water_level for older dates. This feed has stopped at 12.98 ft in recent big tides, so a high of "
             "12.98 may have been higher. Use water_level to find the true height of a storm tide."),
}


def lookup(name: str) -> Measurement:
    if name not in MEASUREMENTS:
        raise ToolError(f"There is no measurement named '{name}'. Choose from: {', '.join(MEASUREMENTS)}.")
    return MEASUREMENTS[name]


def _when(text: str) -> datetime:
    return datetime.fromisoformat(text.replace("Z", "+00:00"))


def _ttl(end: datetime) -> int:
    return 3600 if end < datetime.now(timezone.utc) - timedelta(days=2) else 300


def _export(start: datetime, end: datetime) -> list[dict[str, str]]:
    url = f"{STATION}/exports?" + urlencode(
        {"start": times.utc(start), "end": times.utc(end), "format": "csv"})

    def load() -> list[dict[str, str]]:
        text = web.download(url).decode()
        rows = list(csv.DictReader(line for line in io.StringIO(text) if not line.startswith("#")))
        if len(rows) >= EXPORT_ROWS:
            raise ToolError("The harbor station returned an incomplete answer. Ask for a shorter period.")
        return rows

    return web.cache.get(url, _ttl(end), load)


def _station_points(column: str, start: datetime, end: datetime) -> Points:
    points: Points = []
    cursor = start
    while cursor < end:
        stop = min(cursor + timedelta(days=EXPORT_DAYS), end)
        points += [(_when(row["observed_at"]), float(row[column]))
                   for row in _export(cursor, stop) if row.get(column) and row["kind"] == "archive"]
        cursor = stop
    return points


def _usgs_points(start: datetime, end: datetime) -> Points:
    url = f"{USGS}?" + urlencode({
        "monitoring_location_id": "USGS-420259070105600", "parameter_code": "00065", "statistic_id": "00011",
        "datetime": f"{times.utc(start)}/{times.utc(end)}", "limit": 50000, "skipGeometry": "true",
        "properties": "time_series_id,time,value", "f": "json"})

    def load() -> Points:
        body = json.loads(web.download(url))
        if any(link.get("rel") == "next" for link in body.get("links", [])):
            raise ToolError("The USGS answer was incomplete. Ask for a shorter period.")
        rows = [feature["properties"] for feature in body["features"]]
        return [(_when(row["time"]), float(row["value"])) for row in rows
                if row["time_series_id"] == USGS_SERIES and row["value"] is not None]

    return web.cache.get(url, _ttl(end), load)


def gauge_points(kind: str) -> tuple[Points, str | None]:
    """Read the NOAA gauge. kind is 'observed' or 'forecast'. NOAA marks a missing value as -999."""
    body = web.read_json(NOAA_GAUGE)[kind]
    points = [(_when(row["validTime"]), float(row["primary"])) for row in body["data"]
              if row["primary"] is not None and row["primary"] > -900]
    return points, body.get("issuedTime")


def points(name: str, start: datetime, end: datetime) -> Points:
    """Measured values in the period, oldest first.

    A station value describes the 15 minutes before its timestamp, so the one stamped at the start belongs to
    the period before. A gauge value describes one moment, so the one stamped at the end belongs to the next."""
    item = lookup(name)
    if item.column:
        found = _station_points(item.column, start, end)
    elif name == "water_level":
        found = _usgs_points(start, end)
    else:
        found = gauge_points("observed")[0]
    if item.column:
        return sorted((when, value) for when, value in set(found) if start < when <= end)
    return sorted((when, value) for when, value in set(found) if start <= when < end)


def mean_direction(values: Iterable[float]) -> float | None:
    values = list(values)
    east = fmean(sin(radians(value)) for value in values)
    north = fmean(cos(radians(value)) for value in values)
    if (east * east + north * north) ** 0.5 < 0.05:
        return None  # The wind came from all around, so no average direction exists.
    return round(degrees(atan2(east, north)) % 360, 0) % 360


def summarize(item: Measurement, found: Points, interval: str) -> list[dict]:
    if interval == "raw":
        return [{"time": times.eastern(when), "value": value} for when, value in found]
    groups: dict[datetime, Points] = {}
    for when, value in found:
        # A station value covers the 15 minutes that end at its timestamp.
        local = (when - timedelta(seconds=1) if item.column else when).astimezone(times.EASTERN)
        if interval == "day":
            key = local.replace(hour=0, minute=0, second=0, microsecond=0)
        else:
            key = local.astimezone(timezone.utc).replace(minute=0, second=0, microsecond=0)
        groups.setdefault(key, []).append((when, value))
    rows = []
    for key in sorted(groups):
        values = [value for _, value in groups[key]]
        row: dict = {"start": times.eastern(key), "readings": len(values)}
        if item.combine == "direction":
            row["mean"] = mean_direction(values)
        elif item.combine == "sum":
            row["total"] = round(sum(values), 3)
        else:
            low = min(groups[key], key=lambda point: point[1])
            high = max(groups[key], key=lambda point: point[1])
            row |= {"mean": round(fmean(values), 2), "min": low[1], "max": high[1]}
            if interval == "day":
                row |= {"min_at": times.eastern(low[0]), "max_at": times.eastern(high[0])}
        rows.append(row)
    return rows
