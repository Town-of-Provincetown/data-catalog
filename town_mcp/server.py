"""Data Catalog MCP server. Run with: python -m town_mcp.server"""
from __future__ import annotations

from collections import Counter
from ipaddress import ip_address, ip_network
import os
import threading
import time
from typing import Annotated, Any, Literal

from mcp.server.mcpserver import MCPServer
from mcp.types import ToolAnnotations
from pydantic import Field
from starlette.requests import Request
from starlette.responses import JSONResponse

from . import catalog, forecasts, measurements, times

INSTRUCTIONS = """\
Provincetown's shared Data Catalog: harbor weather, water levels, tides, forecasts, and a register of the
Town's public datasets. Every answer comes from the same approved sources the Town's own tools use.

- Past: get_history. Call list_measurements first to see the names and how far back each one goes.
- Next 2 to 3 days: get_forecast. It gives every model, so report the spread and not only one number.
- Any future date, tides only: get_tides. A tide prediction does not include storm surge or wind.
- How good are the forecasts: check_past_forecast compares an old forecast with what was measured.
- Other datasets, such as parcels, flood maps and by-laws: search_catalog, then get_dataset.

To predict further ahead than the forecasts reach, work from get_history. Say that it is your estimate, give
the period you used, and give a range. The harbor weather station has less than one year of data, so it
cannot show a normal year.

Always tell the reader whether a number was measured, forecast or predicted, and give its time and source.
Never mix water levels in NAVD88 with levels in MLLW. Never fill a gap with a guess.
Times are Eastern. A date with no time means the whole day in Provincetown."""

READ_ONLY = ToolAnnotations(read_only_hint=True, destructive_hint=False, idempotent_hint=True, open_world_hint=True)
MAX_DAYS = {"raw": 7, "hour": 31, "day": 92}

server = MCPServer("provincetown-data-catalog", title="Provincetown Data Catalog", instructions=INSTRUCTIONS,
                   website_url="https://town-of-provincetown.github.io/data-catalog/", version="0.1.0")


@server.tool(title="List measurements", annotations=READ_ONLY, structured_output=False)
def list_measurements() -> dict[str, Any]:
    """List what can be asked for by name: past measurements with their start dates, and forecasts."""
    return {
        "history": {name: {"title": item.title, "unit": item.unit, "begins": item.begins, "source": item.source,
                           **({"note": item.note} if item.note else {})}
                    for name, item in measurements.MEASUREMENTS.items()},
        "forecast": {**{name: {"unit": unit, "reaches": "about 48 hours ahead"}
                        for name, (_, _, unit) in forecasts.FIELDS.items()},
                     forecasts.WATER: {"unit": "ft MLLW", "reaches": "about 72 hours ahead, includes storm surge"}},
        "longest_period_in_days": MAX_DAYS,
    }


@server.tool(title="Get past measurements", annotations=READ_ONLY, structured_output=False)
def get_history(
    measurement: Annotated[str, Field(description="A name from list_measurements, such as wind_gust")],
    start: Annotated[str, Field(description="First day or time, such as 2026-12-24 or 2026-12-24T18:00")],
    end: Annotated[str, Field(description="Last day or time. A date includes that whole day")],
    interval: Annotated[Literal["raw", "hour", "day"], Field(
        description="raw gives every reading for up to 7 days, hour up to 31 days, day up to 92 days")] = "hour",
) -> dict[str, Any]:
    """Get what was measured in the past at Provincetown Harbor, with the mean, lowest and highest values."""
    item = measurements.lookup(measurement)
    first, last = times.window(start, end, MAX_DAYS[interval])
    found = measurements.points(measurement, first, last)
    result: dict[str, Any] = {
        "measurement": measurement, "title": item.title, "unit": item.unit, "kind": "measured",
        "dataset": item.dataset, "source": item.source, "interval": interval, "readings": len(found),
        "first_reading": times.eastern(found[0][0]) if found else None,
        "last_reading": times.eastern(found[-1][0]) if found else None,
        "rows": measurements.summarize(item, found, interval),
    }
    if item.note:
        result["note"] = item.note
    if not found:
        result["message"] = f"Nothing was recorded in this period. This measurement begins: {item.begins}."
    return result


@server.tool(title="Get the current forecast", annotations=READ_ONLY, structured_output=False)
def get_forecast(
    measurement: Annotated[str, Field(description=f"One of: {', '.join(forecasts.NAMES)}")],
    hours: Annotated[int, Field(ge=1, le=72, description="How far ahead to look")] = 48,
) -> dict[str, Any]:
    """Get the forecast at MacMillan Pier from each weather model, or NOAA's water level forecast with surge."""
    return forecasts.current(measurement, hours)


@server.tool(title="Get tide predictions", annotations=READ_ONLY, structured_output=False)
def get_tides(
    start: Annotated[str, Field(description="First day, past or future, such as 2027-07-04")],
    end: Annotated[str, Field(description="Last day, at most 31 days later")],
) -> dict[str, Any]:
    """Get predicted high and low tides for Provincetown on any date. Weather and storm surge are not included."""
    first, last = times.window(start, end, 31)
    return {"kind": "tide prediction", "dataset": "water.astronomical", "unit": "ft MLLW",
            "source": "NOAA CO-OPS, station 8446121", "tides": forecasts.tides(first, last)}


@server.tool(title="Check a past forecast", annotations=READ_ONLY, structured_output=False)
def check_past_forecast(
    measurement: Annotated[str, Field(description=f"One of: {', '.join(forecasts.FIELDS)}")],
    as_of: Annotated[str, Field(description="The past time to look back to, such as 2026-12-24T06:00")],
) -> dict[str, Any]:
    """See the forecast as it stood at a past time, next to what was then measured, with each model's error.
    The archive starts on December 23, 2026."""
    return forecasts.past(measurement, times.parse(as_of))


@server.tool(title="Search the catalog", annotations=READ_ONLY, structured_output=False)
def search_catalog(
    query: Annotated[str, Field(max_length=200, description="Words to look for. Leave empty to list all")] = "",
    limit: Annotated[int, Field(ge=1, le=150)] = 25,
) -> dict[str, Any]:
    """Find a Town dataset by topic, such as parcels, flood, eelgrass, moorings, by-laws or roads."""
    return catalog.search(query, limit)


@server.tool(title="Get one dataset", annotations=READ_ONLY, structured_output=False)
def get_dataset(
    dataset_id: Annotated[str, Field(description="An id from search_catalog, such as flood.exposure")],
    rows: Annotated[int, Field(ge=0, le=catalog.MAX_ROWS, description="Rows to read from the public file")] = 0,
    contains: Annotated[str, Field(max_length=200, description="Keep only rows with this text")] = "",
) -> dict[str, Any]:
    """Get a dataset's full record: source, terms, limits and where it lives. Set rows to also read its public
    file. Many of these files are samples or synthetic, so check the title and quality before using them."""
    return catalog.describe(dataset_id, rows, contains)


@server.custom_route("/healthz", methods=["GET"])
async def healthz(_: Request) -> JSONResponse:
    return JSONResponse({"status": "ok", "datasets": len(catalog.records())})


def visitor(scope: dict) -> str:
    """The address a request came from. Railway's edge sets X-Real-IP itself, so a caller cannot choose it.
    One IPv6 customer holds a whole /64 network, so that network counts as one visitor."""
    given = dict(scope.get("headers") or []).get(b"x-real-ip", b"").decode("latin-1").strip()
    try:
        address = ip_address(given or (scope.get("client") or ("",))[0])
    except ValueError:
        return "unknown"
    return str(ip_network((address, 64), strict=False)) if address.version == 6 else str(address)


class Limit:
    """A ceiling on requests each minute for one visitor, and another for the whole server.

    Many staff arrive from the same AI provider address, so the visitor ceiling is generous. A refused request
    does not count toward the server ceiling, so one visitor can never use up everyone's share."""

    def __init__(self, app: Any, per_minute: int, per_visitor: int) -> None:
        self.app, self.per_minute, self.per_visitor = app, per_minute, per_visitor
        self._lock = threading.Lock()
        self._minute, self._count = 0, 0
        self._visitors: Counter[str] = Counter()

    def _over(self, name: str) -> bool:
        minute = int(time.monotonic() // 60)
        with self._lock:
            if minute != self._minute:
                self._minute, self._count = minute, 0
                self._visitors.clear()
            if self._count >= self.per_minute or self._visitors[name] >= self.per_visitor:
                return True
            self._count += 1
            self._visitors[name] += 1
            return False

    async def __call__(self, scope: dict, receive: Any, send: Any) -> None:
        if scope["type"] == "http" and scope["path"] != "/healthz" and self._over(visitor(scope)):
            response = JSONResponse({"error": "Too many requests. Try again in a minute."}, 429,
                                    headers={"Retry-After": "60"})
            return await response(scope, receive, send)
        await self.app(scope, receive, send)


def build_app() -> Any:
    # Binding to all addresses turns off the localhost-only Host check, which a public host name would fail.
    app = server.streamable_http_app(stateless_http=True, json_response=True, host="0.0.0.0",
                                     max_request_body_size=65536)
    return Limit(app, int(os.environ.get("MCP_REQUESTS_PER_MINUTE", "300")),
                 int(os.environ.get("MCP_REQUESTS_PER_VISITOR", "100")))


def main() -> None:
    import uvicorn

    uvicorn.run(build_app(), host="0.0.0.0", port=int(os.environ.get("PORT", "8080")), access_log=False)


if __name__ == "__main__":
    main()
