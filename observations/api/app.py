"""Read-only HTTP request router for V4 station discovery, latest, history, summaries, and exports (#144)."""

from __future__ import annotations

import hashlib
import json
import os
import re
import uuid
from collections import deque
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs

from observations.contract import format_utc, make_error, parse_utc
from observations.water_forecast.api import PREFIX as WATER_FORECAST_PREFIX
from observations.water_forecast.api import BadRequest, WaterForecastAPI

from .handlers import (
    DatasetPolicy,
    StationRegistration,
    StationRegistry,
    StoreProviderAdapter,
    render_export_csv,
    render_export_json,
)
from .rate_limit import RateLimiter
from .redaction import RESTRICTED_FIELD_NAMES, sanitize_error_message, sanitize_log_entry

SAFE_PARAM_RE = re.compile(r"^[a-z0-9._-]+$")


class ApiError(Exception):
    def __init__(self, code: str, message: str, status: int, *, retryable: bool = False, details: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status = status
        self.retryable = retryable
        self.details = details


def _month_bounds(year_month: str) -> tuple[str, str]:
    m = re.fullmatch(r"(\d{4})-(\d{2})", year_month or "")
    if not m:
        raise ApiError("invalid_month", "month must be YYYY-MM", 400)
    year, month = int(m.group(1)), int(m.group(2))
    if month < 1 or month > 12:
        raise ApiError("invalid_month", "month must be between 01 and 12", 400)
    start_dt = datetime(year, month, 1, 0, 0, 0, tzinfo=timezone.utc) - timedelta(milliseconds=1)
    if month == 12:
        end_dt = datetime(year + 1, 1, 1, 0, 0, 0, tzinfo=timezone.utc) - timedelta(seconds=1)
    else:
        end_dt = datetime(year, month + 1, 1, 0, 0, 0, tzinfo=timezone.utc) - timedelta(seconds=1)
    return format_utc(start_dt, preserve_millis=True), format_utc(end_dt, preserve_millis=True)


class ObservationAPI:
    """In-process read-only HTTP router with strict permissions, rate limits, and zero upstream calls."""

    def __init__(
        self,
        *,
        registry: StationRegistry | None = None,
        store: Any | None = None,
        rate_limiter: RateLimiter | None = None,
        max_range_days: int = 31,
        max_page_size: int = 500,
        max_export_rows: int = 5000,
        allow_synthetic: bool = False,
        water_forecast: WaterForecastAPI | None = None,
    ) -> None:
        self.registry = registry or StationRegistry()
        self.store = store
        self.rate_limiter = rate_limiter or RateLimiter(max_requests=120, window_seconds=60)
        self.max_range_days = max_range_days
        self.max_page_size = max_page_size
        self.max_export_rows = max_export_rows
        self.allow_synthetic = allow_synthetic
        self.water_forecast = water_forecast
        self.audit_log: deque[dict[str, Any]] = deque(maxlen=500)

    def register_provider(
        self,
        station_meta: dict[str, Any],
        *,
        adapter: Any,
        policies: list[DatasetPolicy],
        role_map: dict[str, str],
    ) -> None:
        self.registry.register_provider(
            station_meta,
            adapter=adapter,
            policies=policies,
            role_map=role_map,
        )

    def _json_response(
        self,
        status: int,
        payload: dict[str, Any],
        *,
        cache_control: str = "no-store",
        request_id: str,
        extra_headers: dict[str, str] | None = None,
    ) -> tuple[int, dict[str, str], bytes]:
        raw = (json.dumps(payload, indent=2, allow_nan=False) + "\n").encode("utf-8")
        etag = f'W/"{hashlib.sha256(raw).hexdigest()[:16]}"'
        headers = {
            "Content-Type": "application/json; charset=utf-8",
            "Cache-Control": cache_control,
            "ETag": etag,
            "X-Request-Id": request_id,
            "X-Content-Type-Options": "nosniff",
            # Public read-only data without credentials, so any site may read it.
            "Access-Control-Allow-Origin": "*",
        }
        if extra_headers:
            headers.update(extra_headers)
        return status, headers, raw

    def _error_response(
        self,
        err: ApiError,
        *,
        request_id: str,
        extra_headers: dict[str, str] | None = None,
    ) -> tuple[int, dict[str, str], bytes]:
        safe_msg = sanitize_error_message(err.message)
        safe_details = (
            {k: v for k, v in err.details.items() if k not in RESTRICTED_FIELD_NAMES}
            if err.details
            else None
        )
        body = make_error(
            err.code,
            safe_msg,
            err.status,
            retryable=err.retryable,
            request_id=request_id,
            details=safe_details,
        )
        return self._json_response(
            err.status,
            body,
            cache_control="no-store",
            request_id=request_id,
            extra_headers=extra_headers,
        )

    def _resolve_station(self, station_id: str) -> StationRegistration:
        if not SAFE_PARAM_RE.match(station_id or ""):
            raise ApiError("station_not_found", "Unknown station identifier", 404)
        reg = self.registry.get_station(station_id)
        if reg is None:
            raise ApiError("station_not_found", f"Station {station_id} not found", 404)
        if reg.metadata["access"] in ("restricted", "staff-only") or reg.metadata["status"] == "excluded":
            raise ApiError("access_restricted", "Requested station is not publicly accessible", 403)
        return reg

    def _resolve_policy_for_route(
        self,
        reg: StationRegistration,
        route: str,
        requested_dataset: str | None,
    ) -> DatasetPolicy:
        ds_id = requested_dataset or reg.role_map.get(route)
        if not ds_id:
            if reg.metadata.get("status") == "candidate":
                raise ApiError(
                    "candidate_metadata_only",
                    "Candidate station is metadata-only pending verification and steward release",
                    403,
                )
            raise ApiError("dataset_not_found", f"No {route} dataset registered for station", 404)
        pol = reg.policies.get(ds_id)
        if pol is None:
            raise ApiError("dataset_not_found", f"Dataset {ds_id} not found on station", 404)
        if pol.access in ("restricted", "staff-only") or pol.status == "excluded":
            raise ApiError("access_restricted", "Requested dataset is access-restricted", 403)
        if pol.status == "candidate" or reg.metadata.get("status") == "candidate":
            raise ApiError(
                "candidate_metadata_only",
                "Candidate dataset is metadata-only pending verification and steward release",
                403,
            )
        return pol

    def handle_request(
        self,
        method: str,
        path: str,
        *,
        query_string: str = "",
        client_ip: str = "client",
        now: datetime | None = None,
    ) -> tuple[int, dict[str, str], bytes]:
        request_id = str(uuid.uuid4())[:12]
        cur_now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
        raw_path, _, inline_qs = (path or "/").partition("?")
        clean_path = raw_path.rstrip("/") or "/"
        params = parse_qs(query_string or inline_qs, keep_blank_values=False)

        def qget(name: str, default: str | None = None) -> str | None:
            vals = params.get(name)
            return vals[0] if vals else default

        def finish(status: int, headers: dict[str, str], body: bytes) -> tuple[int, dict[str, str], bytes]:
            self.audit_log.append(
                sanitize_log_entry(
                    {
                        "request_id": request_id,
                        "method": method,
                        "path": clean_path,
                        "status": status,
                        "client_ip": client_ip,
                    }
                )
            )
            return status, headers, body

        if method.upper() not in ("GET", "HEAD"):
            resp = self._error_response(
                ApiError("method_not_allowed", "API is read-only; only GET and HEAD are allowed", 405),
                request_id=request_id,
            )
            return finish(*resp)

        if clean_path == "/healthz":
            resp = self._json_response(
                200,
                {"version": 1, "status": "ok", "service": "observations-api"},
                cache_control="no-store",
                request_id=request_id,
            )
            return finish(*resp)

        if clean_path == "/readyz":
            try:
                if self.store is not None and hasattr(self.store, "stats"):
                    self.store.stats()
            except Exception as exc:
                resp = self._error_response(
                    ApiError("storage_unavailable", sanitize_error_message(str(exc)), 503, retryable=True),
                    request_id=request_id,
                )
                return finish(*resp)
            resp = self._json_response(
                200,
                {"version": 1, "status": "ready"},
                cache_control="no-store",
                request_id=request_id,
            )
            return finish(*resp)

        # Rate limiting on data & discovery routes
        allowed, remaining, retry_after = self.rate_limiter.allow(client_ip)
        if not allowed:
            resp = self._error_response(
                ApiError("rate_limited", "Rate limit exceeded; retry after backoff", 429, retryable=True),
                request_id=request_id,
                extra_headers={"Retry-After": str(retry_after)},
            )
            return finish(*resp)

        rl_headers = {"X-RateLimit-Remaining": str(remaining)}

        try:
            if clean_path == "/v1/environment/stations":
                stations = self.registry.list_public_stations()
                resp = self._json_response(
                    200,
                    {"version": 1, "stations": stations, "count": len(stations)},
                    cache_control="public, max-age=60",
                    request_id=request_id,
                    extra_headers=rl_headers,
                )
                return finish(*resp)

            if self.water_forecast is not None and clean_path.startswith(WATER_FORECAST_PREFIX + "/"):
                try:
                    found = self.water_forecast.get(clean_path[len(WATER_FORECAST_PREFIX):], qget)
                except BadRequest as exc:
                    raise ApiError("invalid_query", str(exc), 400) from exc
                if found is None:
                    raise ApiError("not_found", f"Route {clean_path} not found", 404)
                payload, max_age = found
                resp = self._json_response(
                    200,
                    payload,
                    cache_control=f"public, max-age={max_age}",
                    request_id=request_id,
                    extra_headers=rl_headers,
                )
                return finish(*resp)

            m_ds = re.fullmatch(r"/v1/environment/datasets/([^/]+)", clean_path)
            if m_ds:
                ds_id = m_ds.group(1)
                hit = self.registry.get_dataset(ds_id)
                if hit is None:
                    raise ApiError("dataset_not_found", f"Dataset {ds_id} not found", 404)
                reg, pol = hit
                if pol.access in ("restricted", "staff-only") or pol.status == "excluded" or reg.metadata["access"] in ("restricted", "staff-only"):
                    raise ApiError("access_restricted", "Requested dataset is access-restricted", 403)
                payload = {
                    "version": 1,
                    "dataset": pol.dataset_id,
                    "edition": pol.edition,
                    "station": reg.station,
                    "status": pol.status,
                    "access": pol.access,
                    "permitted_fields": list(pol.allowed_fields),
                    "links": reg.metadata["links"] if pol.status == "approved" else {"self": reg.metadata["links"]["self"]},
                }
                resp = self._json_response(
                    200,
                    payload,
                    cache_control="public, max-age=60",
                    request_id=request_id,
                    extra_headers=rl_headers,
                )
                return finish(*resp)

            m_st = re.fullmatch(r"/v1/environment/stations/([^/]+)(?:/(latest|history|summaries|exports))?", clean_path)
            if not m_st:
                raise ApiError("not_found", f"Route {clean_path} not found", 404)

            station_id = m_st.group(1)
            route = m_st.group(2)
            reg = self._resolve_station(station_id)

            if route is None:
                resp = self._json_response(
                    200,
                    reg.metadata,
                    cache_control="public, max-age=60",
                    request_id=request_id,
                    extra_headers=rl_headers,
                )
                return finish(*resp)

            ds_override = qget("dataset")
            pol = self._resolve_policy_for_route(reg, route, ds_override)
            adapter = reg.adapter

            if route == "latest":
                sensor = qget("sensor")
                latest_payload = adapter.get_latest(
                    station_id,
                    now=cur_now,
                    sensor=sensor,
                    ds_policy=pol,
                )
                resp = self._json_response(
                    200,
                    latest_payload,
                    cache_control="public, max-age=15, must-revalidate",
                    request_id=request_id,
                    extra_headers=rl_headers,
                )
                return finish(*resp)

            if route == "history":
                start = qget("start")
                end = qget("end")
                if not start or not end:
                    raise ApiError("missing_time_bounds", "History queries require UTC start and end timestamps ending in Z", 400)
                try:
                    s_dt = parse_utc(start)
                    e_dt = parse_utc(end)
                except ValueError as exc:
                    raise ApiError("invalid_timestamp", str(exc), 400) from exc
                if e_dt < s_dt:
                    raise ApiError("invalid_time_range", "end must be >= start", 400)
                if (e_dt - s_dt) > timedelta(days=self.max_range_days):
                    raise ApiError(
                        "range_too_large",
                        f"Requested range exceeds {self.max_range_days}-day limit",
                        400,
                    )

                kind = qget("kind")
                if kind is not None and kind not in ("current", "archive", "local"):
                    raise ApiError("invalid_kind", f"Kind {kind!r} is not permitted on observation history route", 400)
                sensor = qget("sensor")
                cursor = qget("cursor")
                raw_limit = qget("limit", "200")
                try:
                    limit = int(raw_limit)
                except ValueError as exc:
                    raise ApiError("invalid_limit", "limit must be an integer", 400) from exc
                if limit < 1 or limit > self.max_page_size:
                    raise ApiError("invalid_limit", f"limit must be between 1 and {self.max_page_size}", 400)

                try:
                    history_payload = adapter.get_history(
                        station_id,
                        start=start,
                        end=end,
                        kind=kind,
                        sensor=sensor,
                        cursor=cursor,
                        limit=limit,
                        now=cur_now,
                        ds_policy=pol,
                    )
                except ValueError as exc:
                    raise ApiError("invalid_query", str(exc), 400) from exc

                resp = self._json_response(
                    200,
                    history_payload,
                    cache_control="public, max-age=60, must-revalidate",
                    request_id=request_id,
                    extra_headers=rl_headers,
                )
                return finish(*resp)

            if route == "summaries":
                period_kind = qget("period_kind")
                if period_kind is not None and period_kind not in ("hourly", "daily", "monthly"):
                    raise ApiError("invalid_period_kind", "period_kind must be hourly, daily, or monthly", 400)
                period_label = qget("period") or qget("period_label_eastern")
                summaries = adapter.get_summaries(
                    station_id,
                    period_kind=period_kind,
                    period_label_eastern=period_label,
                )
                payload = {
                    "version": 1,
                    "station": station_id,
                    "dataset": pol.dataset_id,
                    "edition": pol.edition,
                    "data_kind": "derived_summary",
                    "attribution": reg.metadata["attribution"],
                    "summaries": summaries,
                }
                resp = self._json_response(
                    200,
                    payload,
                    cache_control="public, max-age=120",
                    request_id=request_id,
                    extra_headers=rl_headers,
                )
                return finish(*resp)

            if route == "exports":
                fmt = (qget("format") or "json").lower()
                if fmt not in ("json", "csv"):
                    raise ApiError("invalid_format", "Export format must be json or csv", 400)
                month = qget("month")
                if month:
                    start, end = _month_bounds(month)
                else:
                    start = qget("start")
                    end = qget("end")
                    if not start or not end:
                        raise ApiError("missing_time_bounds", "Export requires month=YYYY-MM or start/end UTC timestamps", 400)
                    try:
                        s_dt = parse_utc(start)
                        e_dt = parse_utc(end)
                    except ValueError as exc:
                        raise ApiError("invalid_timestamp", str(exc), 400) from exc
                    if (e_dt - s_dt) > timedelta(days=32):
                        raise ApiError("range_too_large", "Export range exceeds 32-day window", 400)

                kind = qget("kind", "archive")
                all_rows: list[dict[str, Any]] = []
                last_payload: dict[str, Any] | None = None
                cursor = None
                while len(all_rows) < self.max_export_rows:
                    page = adapter.get_history(
                        station_id,
                        start=start,
                        end=end,
                        kind=kind,
                        sensor=qget("sensor"),
                        cursor=cursor,
                        limit=min(500, self.max_export_rows - len(all_rows)),
                        now=cur_now,
                        ds_policy=pol,
                    )
                    last_payload = page
                    all_rows.extend(page["rows"])
                    cursor = page["next_cursor"]
                    if not cursor:
                        break
                assert last_payload is not None
                combined_payload = dict(last_payload)
                combined_payload["rows"] = all_rows

                if fmt == "csv":
                    text, sha = render_export_csv(
                        all_rows,
                        station=station_id,
                        dataset=pol.dataset_id,
                        attribution=reg.metadata["attribution"],
                    )
                    ctype = "text/csv; charset=utf-8"
                else:
                    text, sha = render_export_json(
                        combined_payload,
                        dataset=pol.dataset_id,
                        attribution=reg.metadata["attribution"],
                    )
                    ctype = "application/json; charset=utf-8"

                raw = text.encode("utf-8")
                headers = {
                    "Content-Type": ctype,
                    "Cache-Control": "public, max-age=300",
                    "ETag": f'W/"{sha[:16]}"',
                    "X-Content-SHA256": sha,
                    "Content-Disposition": f'attachment; filename="{station_id}-export.{fmt}"',
                    "X-Request-Id": request_id,
                    "X-Content-Type-Options": "nosniff",
                    "Access-Control-Allow-Origin": "*",
                    **rl_headers,
                }
                return finish(200, headers, raw)

        except ApiError as api_err:
            resp = self._error_response(api_err, request_id=request_id, extra_headers=rl_headers)
            return finish(*resp)
        except Exception as exc:
            resp = self._error_response(
                ApiError("internal_error", sanitize_error_message(str(exc)), 500, retryable=False),
                request_id=request_id,
                extra_headers=rl_headers,
            )
            return finish(*resp)

        raise ApiError("not_found", "Unknown route", 404)


def build_default_api(
    store: Any,
    *,
    allow_synthetic: bool = False,
    enable_usgs: bool = True,
    enable_weatherlink: bool = False,
    rate_limiter: RateLimiter | None = None,
    water_forecast: WaterForecastAPI | None = None,
) -> ObservationAPI:
    """Create ObservationAPI pre-wired with standard USGS & WeatherLink discovery metadata."""
    api = ObservationAPI(
        store=store,
        rate_limiter=rate_limiter,
        allow_synthetic=allow_synthetic,
        water_forecast=water_forecast,
    )
    if enable_usgs:
        usgs_meta = {
            "version": 1,
            "station": "usgs-macmillan",
            "title": "USGS MacMillan Pier Tide Gauge (USGS-420259070105600)",
            "provider": "U.S. Geological Survey (USGS) National Water Information System",
            "steward": "Town of Provincetown Harbormaster",
            "dataset": "water.station-usgs-macmillan",
            "edition": "2026-12-15.1",
            "access": "public",
            "status": "approved" if os.environ.get("OBS_USGS_SERVICE_STATUS", "candidate") == "approved" else "candidate",
            "synthetic": allow_synthetic,
            "location": {
                "crs": "EPSG:4326",
                "latitude": 42.04972222222222,
                "longitude": -70.18222222222222,
                "place": "MacMillan Pier, Provincetown Harbor, MA",
            },
            "vertical_datum": {
                "datum": "NAVD88",
                "epoch": "1988",
                "units": "ft",
                "positive": "up",
                "gage_zero_altitude": 0.0,
            },
            "sensors": [
                {
                    "sensor": "gage_height",
                    "measures": ["gage_height_ft_navd88"],
                    "units": {"gage_height_ft_navd88": "ft"},
                    "cadence_seconds": 360,
                    "max_age_seconds": 1200,
                    "permitted_fields": ["gage_height_ft_navd88", "approval_status", "qualifier"],
                }
            ],
            "links": {
                "self": "/v1/environment/stations/usgs-macmillan",
                "latest": "/v1/environment/stations/usgs-macmillan/latest",
                "history": "/v1/environment/stations/usgs-macmillan/history",
                "summaries": "/v1/environment/stations/usgs-macmillan/summaries",
                "exports": "/v1/environment/stations/usgs-macmillan/exports",
                "catalog_record": "products/water/records/water.station-usgs-macmillan/2026-12-15.1.json",
            },
            "attribution": "U.S. Geological Survey (USGS) National Water Information System, station USGS-420259070105600, via Town of Provincetown",
            "limitations": [
                "Native feet NAVD88 only; never convert silently to NOAA MLLW or apply NWS flood thresholds.",
                "Recent readings are Provisional and subject to USGS revision or withdrawal.",
            ],
        }
        status_flag = usgs_meta["status"]
        usgs_policies = [
            DatasetPolicy("water.station-usgs-macmillan", "2026-12-15.1", "usgs-macmillan", "station", status_flag, "public", ("gage_height_ft_navd88",)),
            DatasetPolicy("water.observed-usgs-macmillan", "2026-12-15.1", "usgs-macmillan", "observed", status_flag, "public", ("gage_height_ft_navd88",), max_age_seconds=1200, cadence_seconds=360),
            DatasetPolicy("water.history-usgs-macmillan", "2026-12-15.1", "usgs-macmillan", "history", status_flag, "public", ("gage_height_ft_navd88",), cadence_seconds=360),
            DatasetPolicy("water.summary-usgs-macmillan", "2026-12-15.1", "usgs-macmillan", "summary", status_flag, "public", ("max_ft_navd88", "min_ft_navd88", "observed_range_ft")),
        ]
        adapter = StoreProviderAdapter(
            store,
            station_meta=usgs_meta,
            dataset_policies={p.dataset_id: p for p in usgs_policies},
            allow_synthetic=allow_synthetic,
            expected_step_seconds=360,
        )
        api.register_provider(
            usgs_meta,
            adapter=adapter,
            policies=usgs_policies,
            role_map={
                "latest": "water.observed-usgs-macmillan",
                "history": "water.history-usgs-macmillan",
                "summaries": "water.summary-usgs-macmillan",
                "exports": "water.history-usgs-macmillan",
            },
        )
    if enable_weatherlink:
        wl_status = "approved" if os.environ.get("OBS_WEATHERLINK_SERVICE_STATUS", "candidate") == "approved" else "candidate"
        wl_approved = wl_status == "approved"
        wl_meta = {
            "version": 1,
            "station": "harbor-weather",
            "title": "Provincetown Harbor Weather Station",
            "provider": "Town of Provincetown via Davis WeatherLink",
            "steward": "Town of Provincetown Harbormaster",
            "dataset": "weather.station-harbor",
            "edition": "2026-12-24.1",
            "access": "public",
            "status": wl_status,
            "synthetic": allow_synthetic,
            "location": {
                "crs": "EPSG:4326",
                "latitude": 42.0497,
                "longitude": -70.1822,
                "place": "MacMillan Pier, subject to confirming the installation",
            },
            "vertical_datum": None,
            "sensors": [
                {
                    "sensor": "outdoor",
                    "measures": ["wind_speed_kt", "wind_gust_kt", "wind_from_deg_true", "temp_f", "rh_pct", "rain_in"],
                    "units": {"wind_speed_kt": "kn", "wind_gust_kt": "kn", "wind_from_deg_true": "deg_true", "temp_f": "degF", "rh_pct": "percent", "rain_in": "in"},
                    "cadence_seconds": 300,
                    "max_age_seconds": 900,
                    "permitted_fields": ["wind_speed_kt", "wind_speed_avg_2m_kt", "wind_speed_avg_10m_kt", "wind_gust_kt", "wind_gust_2m_kt", "wind_from_deg_true", "wind_gust_from_deg_true", "temp_f", "temp_hi_f", "temp_lo_f", "rh_pct", "dew_point_f", "rain_rate_in_hr", "rain_in", "rain_day_cumulative_in", "solar_wm2", "uv_index"],
                },
                {
                    "sensor": "barometer",
                    "measures": ["bar_sea_level_inhg", "bar_sea_level_hpa"],
                    "units": {"bar_sea_level_inhg": "inHg", "bar_sea_level_hpa": "hPa"},
                    "cadence_seconds": 300,
                    "max_age_seconds": 900,
                    "permitted_fields": ["bar_sea_level_inhg", "bar_sea_level_hpa", "bar_absolute_inhg", "bar_trend_inhg_3h"],
                },
            ],
            "links": {
                "self": "/v1/environment/stations/harbor-weather",
                "latest": "/v1/environment/stations/harbor-weather/latest" if wl_approved else None,
                "history": "/v1/environment/stations/harbor-weather/history" if wl_approved else None,
                "summaries": None,
                "exports": "/v1/environment/stations/harbor-weather/exports" if wl_approved else None,
                "catalog_record": "products/weather/records/weather.station-harbor/2026-12-24.1.json",
            },
            "attribution": "Town of Provincetown via Davis WeatherLink",
            "limitations": [
                "Sensor siting and calibration are not verified.",
                "Sea-level pressure equals absolute pressure because the station elevation is set to zero.",
                "Do not use these readings alone for navigation or safety decisions.",
            ],
        }
        wl_fields = (
            "wind_speed_kt", "wind_speed_avg_2m_kt", "wind_speed_avg_10m_kt",
            "wind_gust_kt", "wind_gust_2m_kt", "wind_from_deg_true", "wind_gust_from_deg_true",
            "temp_f", "temp_hi_f", "temp_lo_f", "rh_pct", "dew_point_f",
            "bar_sea_level_inhg", "bar_sea_level_hpa", "bar_absolute_inhg", "bar_trend_inhg_3h",
            "rain_rate_in_hr", "rain_in", "rain_day_cumulative_in", "solar_wm2", "uv_index",
        )
        wl_policies = [
            DatasetPolicy("weather.station-harbor", "2026-12-24.1", "harbor-weather", "station", wl_status, "public", wl_fields),
            DatasetPolicy("weather.observed-harbor", "2026-12-24.1", "harbor-weather", "observed", wl_status, "public", wl_fields, max_age_seconds=900, cadence_seconds=300),
            DatasetPolicy("weather.history-harbor", "2026-12-24.1", "harbor-weather", "history", wl_status, "public", wl_fields, cadence_seconds=900),
            DatasetPolicy("weather.summary-harbor", "2026-12-15.1", "harbor-weather", "summary", "candidate", "public", ("wind_speed_mean_kt", "rain_total_in")),
        ]
        adapter = StoreProviderAdapter(
            store,
            station_meta=wl_meta,
            dataset_policies={p.dataset_id: p for p in wl_policies},
            allow_synthetic=allow_synthetic,
            expected_step_seconds=900,
        )
        api.register_provider(
            wl_meta,
            adapter=adapter,
            policies=wl_policies,
            role_map={
                "latest": "weather.observed-harbor",
                "history": "weather.history-harbor",
                "summaries": "weather.summary-harbor",
                "exports": "weather.history-harbor",
            },
        )
    return api
