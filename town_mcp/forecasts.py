"""What is expected: current model forecasts, tide predictions, and forecasts as they stood in the past."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from statistics import fmean
from urllib.parse import urlencode

from mcp.server.mcpserver.exceptions import ToolError

from . import measurements, times, web

SITE = "https://town-of-provincetown.github.io/data-catalog/data/forecasts"
ARCHIVE = "https://forecast-history-reader-production.up.railway.app/v1"
TIDES = "https://api.tidesandcurrents.noaa.gov/api/prod/datagetter"
PLACE = "macmillan_pier"
# name: (catalog layer, field in the forecast file, unit)
FIELDS = {
    "wind_speed": ("wind", "wind_speed_kt", "kn"),
    "wind_gust": ("wind", "wind_gust_kt", "kn"),
    "wind_direction": ("wind", "wind_from_deg", "degrees true"),
    "pressure": ("pressure", "mslp_hpa", "hPa"),
    "wave_height": ("waves", "wave_height_ft", "ft"),
    "wave_period": ("waves", "wave_period_s", "s"),
}
WATER = "water_level_mllw"
NAMES = [*FIELDS, WATER]


def check(name: str, allowed: list[str]) -> None:
    if name not in allowed:
        raise ToolError(f"There is no forecast named '{name}'. Choose from: {', '.join(allowed)}.")


def _series(subset: dict, field: str) -> dict[datetime, float]:
    station = subset["stations"][PLACE]
    if station["status"] != "available":
        return {}
    return {measurements._when(when): row[field]
            for when, row in zip(subset["valid_times"], station["series"], strict=True)
            if row and row.get(field) is not None}


def _describe(subset: dict) -> dict:
    return {"model": subset["model"], "dataset": subset["dataset"], "run_time": subset["run_time"],
            "issued_at": subset["issued_at"], "expires_at": subset["expires_at"],
            "attribution": subset["attribution"], "limitations": subset["limitations"]}


def _table(series: dict[str, dict[datetime, float]], start: datetime, end: datetime) -> list[dict]:
    moments = sorted({when for values in series.values() for when in values if start <= when <= end})
    return [{"time": times.eastern(when),
             **{model: values[when] for model, values in series.items() if when in values}}
            for when in moments]


def _key(dataset: str) -> str:
    return dataset.rsplit(".", 1)[1]


def current(name: str, hours: int) -> dict:
    check(name, NAMES)
    now = datetime.now(timezone.utc)
    end = now + timedelta(hours=hours)
    if name == WATER:
        found, issued = measurements.gauge_points("forecast")
        series = {"noaa": dict(found)}
        expires = measurements._when(issued) + timedelta(hours=6) if issued else now
        models = {"noaa": {"model": "NOAA water level forecast with storm surge, gauge PVHM3",
                           "dataset": "water.forecast", "issued_at": issued, "expires_at": times.utc(expires),
                           "attribution": "NOAA National Water Prediction Service"}}
        unit = "ft MLLW"
    else:
        layer, field, unit = FIELDS[name]
        index = web.read_json(f"{SITE}/index.json")["datasets"]
        wanted = [entry for entry in index.values() if entry["layer"] == layer]

        def load(entry: dict) -> dict:
            return web.read_json(
                f"{SITE}/runs/{entry['dataset']}/{entry['current_run']}/{layer}/harbor.json", 3600)

        with ThreadPoolExecutor(4) as pool:
            subsets = list(pool.map(load, wanted))
        series = {_key(subset["dataset"]): _series(subset, field) for subset in subsets}
        models = {_key(subset["dataset"]): _describe(subset) for subset in subsets}
    for model in models.values():
        model["expired"] = measurements._when(model["expires_at"]) <= now
    rows = _table(series, now, end)
    result = {"measurement": name, "unit": unit, "kind": "forecast", "place": "MacMillan Pier",
              "models": models, "forecast": rows}
    if not rows:
        result["message"] = "No current forecast covers this period. Do not use an older one in its place."
    elif any(model["expired"] for model in models.values()):
        result["message"] = "At least one model here has expired. Say so if you use it."
    return result


def tides(start: datetime, end: datetime) -> list[dict]:
    query = urlencode({"product": "predictions", "station": "8446121", "datum": "MLLW", "units": "english",
                       "time_zone": "gmt", "interval": "hilo", "format": "json",
                       "begin_date": start.strftime("%Y%m%d %H:%M"), "end_date": end.strftime("%Y%m%d %H:%M")})
    body = web.read_json(f"{TIDES}?{query}", 86400)
    if "predictions" not in body:
        raise ToolError("NOAA has no tide predictions for these dates.")
    rows = []
    for row in body["predictions"]:
        when = datetime.strptime(row["t"], "%Y-%m-%d %H:%M").replace(tzinfo=timezone.utc)
        rows.append({"time": times.eastern(when), "tide": "high" if row["type"].startswith("H") else "low",
                     "height_ft_mllw": round(float(row["v"]), 2)})
    return rows


def _edition(as_of: datetime) -> dict:
    """The last forecast release that the Town had published at this moment."""
    for back in range(2):
        day = (as_of - timedelta(days=back)).date().isoformat()
        listed = web.read_json(f"{ARCHIVE}/days/{day}.json")["editions"]
        before = [entry for entry in listed if measurements._when(entry["captured_at"]) <= as_of]
        if before:
            digest = max(before, key=lambda entry: entry["captured_at"])["sha256"]
            return web.read_verified(f"{ARCHIVE}/editions/{digest}.json", digest)
    raise ToolError("The archive has no forecast from this time. It starts on December 23, 2026.")


def _difference(name: str, forecast: float, measured: float) -> float:
    change = forecast - measured
    return (change + 180) % 360 - 180 if name == "wind_direction" else change


def past(name: str, as_of: datetime) -> dict:
    check(name, list(FIELDS))
    now = datetime.now(timezone.utc)
    if as_of > now:
        raise ToolError("Give a time in the past. Use get_forecast for the current forecast.")
    layer, field, unit = FIELDS[name]
    edition = _edition(as_of)

    def load(dataset: str) -> dict:
        run = edition["datasets"][dataset]["run_id"]
        digest = edition["files"][f"runs/{dataset}/{run}/{layer}/harbor.json"]["sha256"]
        return web.read_verified(f"{ARCHIVE}/objects/{digest}", digest)

    wanted = [dataset for dataset in edition["datasets"] if dataset.startswith(f"forecast.{layer}.")]
    with ThreadPoolExecutor(4) as pool:
        subsets = list(pool.map(load, wanted))
    series = {_key(subset["dataset"]): _series(subset, field) for subset in subsets}
    models = {_key(subset["dataset"]): _describe(subset) for subset in subsets}
    end = max((when for values in series.values() for when in values), default=as_of)
    rows = _table(series, as_of, end)
    result = {"measurement": name, "unit": unit, "as_of": times.eastern(as_of),
              "published_at": times.eastern(measurements._when(edition["captured_at"])),
              "place": "MacMillan Pier", "models": models, "forecast": rows}
    if name not in measurements.MEASUREMENTS:
        result["message"] = "The Town has no wave sensor, so this forecast cannot be checked against a measurement."
        return result
    # The station averages over 15 minutes, so a model hour matches the reading that ends at that moment.
    measured = dict(measurements.points(name, as_of - timedelta(minutes=1), min(end, now)))
    for row in rows:
        when = measurements._when(row["time"])
        if when in measured:
            row["measured"] = measured[when]
    score = {}
    for model, values in series.items():
        errors = [_difference(name, value, measured[when]) for when, value in values.items()
                  if when >= as_of and when in measured]
        if errors:
            score[model] = {"hours_compared": len(errors), "average_miss": round(fmean(map(abs, errors)), 2),
                            "average_bias": round(fmean(errors), 2)}
    result["score"] = score
    result["message"] = ("A positive bias means the model forecast was higher than the measurement. "
                         "One forecast is a small sample. Check several dates before you trust one model more.")
    if name == "wind_gust":
        result["message"] += (" Each reading is the strongest gust in 15 minutes. Some models give the strongest "
                              "gust in up to 3 hours, so expect those to read higher.")
    return result
