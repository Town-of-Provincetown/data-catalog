"""USGS MacMillan Pier gauge (USGS-420259070105600) OGC continuous API importer (#141)."""

from __future__ import annotations

import json
import math
import sqlite3
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable

USGS_SITE_ID = "USGS-420259070105600"
USGS_SERIES_ID = "5a8911f1ef0b473dbbb3e5f0ea5618b5"
USGS_PARAM_CODE = "00065"
USGS_STATISTIC_ID = "00011"
USGS_UNIT = "ft"
USGS_DATUM = "NAVD88"
USGS_ALTITUDE_FT = 0.0
USGS_BEGIN_UTC = "2014-12-31T05:00:00Z"
USGS_MAX_AGE_SECONDS = 1200

USGS_OGC_BASE = "https://api.waterdata.usgs.gov/ogcapi/v1"
USGS_LOCATION_URL = f"{USGS_OGC_BASE}/collections/monitoring-locations/items/{USGS_SITE_ID}?f=json"
USGS_SERIES_METADATA_URL = f"{USGS_OGC_BASE}/collections/time-series-metadata/items/{USGS_SERIES_ID}?f=json"
USGS_CONTINUOUS_URL = f"{USGS_OGC_BASE}/collections/continuous/items"
USGS_ATTRIBUTION = "U.S. Geological Survey (USGS) National Water Information System, via Town of Provincetown"
USER_AGENT = "TownOfProvincetown-DataCatalog/1.0 (+https://town-of-provincetown.github.io/data-catalog/)"


def parse_iso_utc(value: str) -> datetime:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"Invalid timestamp: {value!r}")
    text = value.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    dt = datetime.fromisoformat(text)
    if dt.tzinfo is None:
        raise ValueError(f"Timezone-naive timestamp rejected: {value!r}")
    return dt.astimezone(timezone.utc)


def format_utc(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_usgs_feature(
    feature: dict[str, Any],
    *,
    retrieved_at: str,
    allow_synthetic: bool = False,
    expected_site: str = USGS_SITE_ID,
    expected_series: str = USGS_SERIES_ID,
    mapping_version: str = "usgs-v1",
) -> dict[str, Any]:
    """Validate and map one USGS OGC continuous Feature to the V4 observation envelope."""
    if not isinstance(feature, dict) or feature.get("type") != "Feature":
        raise ValueError("Expected GeoJSON Feature")
    props = feature.get("properties")
    if not isinstance(props, dict):
        raise ValueError("Missing Feature properties")

    if not allow_synthetic and (
        feature.get("synthetic") is True
        or props.get("synthetic") is True
        or props.get("kind") == "simulation"
    ):
        raise ValueError("Simulated or synthetic payload rejected in USGS live importer")

    site_id = props.get("monitoring_location_id")
    if site_id != expected_site:
        raise ValueError(f"Unexpected monitoring_location_id {site_id!r}; expected {expected_site!r}")

    series_id = props.get("time_series_id")
    if series_id is not None and series_id != expected_series:
        raise ValueError(f"Unexpected time_series_id {series_id!r}; expected {expected_series!r}")

    param = props.get("parameter_code")
    if param != USGS_PARAM_CODE:
        raise ValueError(f"Unexpected parameter_code {param!r}; expected {USGS_PARAM_CODE!r}")

    stat = props.get("statistic_id")
    if stat != USGS_STATISTIC_ID:
        raise ValueError(f"Unexpected statistic_id {stat!r}; expected {USGS_STATISTIC_ID!r}")

    unit = props.get("unit_of_measure")
    if unit != USGS_UNIT:
        raise ValueError(f"Unexpected unit_of_measure {unit!r}; expected {USGS_UNIT!r}")

    raw_time = props.get("time")
    if not raw_time:
        raise ValueError("Missing observation time")
    obs_dt = parse_iso_utc(raw_time)
    obs_iso = format_utc(obs_dt)
    ret_iso = format_utc(parse_iso_utc(retrieved_at))
    exp_iso = format_utc(obs_dt + timedelta(seconds=USGS_MAX_AGE_SECONDS))

    raw_mod = props.get("last_modified")
    rev_iso = format_utc(parse_iso_utc(raw_mod)) if raw_mod else obs_iso

    raw_val = props.get("value")
    if raw_val is None or raw_val == "":
        num_val = None
        quality = "missing"
    else:
        num_val = float(raw_val)
        if not math.isfinite(num_val):
            raise ValueError(f"Non-finite gage height value: {raw_val!r}")
        approval_raw = str(props.get("approval_status") or "").strip().lower()
        quality = "approved" if approval_raw == "approved" else "provisional"

    approval_status = props.get("approval_status")
    qualifier = props.get("qualifier")
    if qualifier is not None:
        qualifier = str(qualifier)

    return {
        "version": 1,
        "dataset": "water.observed-usgs-macmillan",
        "edition": "2026-12-15.1",
        "station": "usgs-macmillan",
        "sensor": "gage_height",
        "source": "usgs",
        "series": series_id or expected_series,
        "statistic": USGS_STATISTIC_ID,
        "kind": "current",
        "observed_at": obs_iso,
        "window_start_at": None,
        "window_end_at": None,
        "interval_s": 0,
        "retrieved_at": ret_iso,
        "provider_revised_at": rev_iso,
        "expires_at": exp_iso,
        "values": {"gage_height_ft_navd88": num_val},
        "units": {"gage_height_ft_navd88": USGS_UNIT},
        "vertical_reference": {
            "datum": USGS_DATUM,
            "epoch": None,
            "units": USGS_UNIT,
            "positive": "up",
        },
        "quality": quality,
        "approval_status": approval_status,
        "qualifier": qualifier,
        "permitted_fields": ["gage_height_ft_navd88"],
        "attribution": USGS_ATTRIBUTION,
        "mapping_version": mapping_version,
        "withdrawn": False,
        "synthetic": bool(props.get("synthetic", False)),
    }


def parse_usgs_response(
    payload: dict[str, Any],
    *,
    retrieved_at: str,
    allow_synthetic: bool = False,
) -> tuple[list[dict[str, Any]], str | None]:
    """Validate a USGS OGC FeatureCollection response and extract rows + next link."""
    if not isinstance(payload, dict) or payload.get("type") != "FeatureCollection":
        raise ValueError("Incomplete or malformed USGS response: expected FeatureCollection")
    features = payload.get("features")
    if not isinstance(features, list):
        raise ValueError("Incomplete USGS response: missing features list")
    returned = payload.get("numberReturned")
    if isinstance(returned, int) and returned != len(features):
        raise ValueError(f"Incomplete USGS response: numberReturned={returned} != len={len(features)}")

    rows = [
        parse_usgs_feature(feat, retrieved_at=retrieved_at, allow_synthetic=allow_synthetic)
        for feat in features
    ]
    links = payload.get("links") or []
    next_url = next((lnk.get("href") for lnk in links if isinstance(lnk, dict) and lnk.get("rel") == "next"), None)
    return rows, next_url


def build_continuous_url(
    start_utc: str,
    end_utc: str,
    *,
    limit: int = 5000,
    site_id: str = USGS_SITE_ID,
) -> str:
    s_iso = format_utc(parse_iso_utc(start_utc))
    e_iso = format_utc(parse_iso_utc(end_utc))
    if parse_iso_utc(e_iso) < parse_iso_utc(s_iso):
        raise ValueError("end_utc must be >= start_utc")
    # Omit sortby so USGS cursor pagination works across all pages.
    qs = urllib.parse.urlencode(
        {
            "monitoring_location_id": site_id,
            "parameter_code": USGS_PARAM_CODE,
            "statistic_id": USGS_STATISTIC_ID,
            "datetime": f"{s_iso}/{e_iso}",
            "limit": str(limit),
            "f": "json",
        }
    )
    return f"{USGS_CONTINUOUS_URL}?{qs}"


def _default_http_get(url: str, timeout: int = 20) -> tuple[int, dict[str, str], bytes]:
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "application/geo+json,application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            headers = {k.lower(): v for k, v in resp.headers.items()}
            return int(resp.status), headers, resp.read()
    except urllib.error.HTTPError as exc:
        headers = {k.lower(): v for k, v in (exc.headers.items() if exc.headers else [])}
        return int(exc.code), headers, exc.read()


def fetch_usgs_window(
    start_utc: str,
    end_utc: str,
    *,
    limit: int = 5000,
    timeout: int = 20,
    max_retries: int = 3,
    backoff_seconds: tuple[float, ...] = (0.5, 1.5, 3.0),
    fetcher: Callable[[str, int], tuple[int, dict[str, str], bytes]] | None = None,
    sleep_fn: Callable[[float], None] = time.sleep,
    now_fn: Callable[[], datetime] | None = None,
    allow_synthetic: bool = False,
) -> dict[str, Any]:
    """Fetch and validate all pages for a bounded UTC window from USGS OGC continuous API."""
    get_fn = fetcher or _default_http_get
    clock = now_fn or (lambda: datetime.now(timezone.utc))
    url: str | None = build_continuous_url(start_utc, end_utc, limit=limit)
    seen_urls: set[str] = set()
    all_rows: list[dict[str, Any]] = []
    pages = 0

    while url:
        if url in seen_urls:
            raise ValueError(f"Duplicate next link loop detected: {url}")
        seen_urls.add(url)

        payload_bytes: bytes | None = None
        last_err: str | None = None
        for attempt in range(max_retries + 1):
            status, headers, body = get_fn(url, timeout)
            if status == 200:
                payload_bytes = body
                break
            if status in (429, 500, 502, 503, 504) and attempt < max_retries:
                low_headers = {k.lower(): v for k, v in (headers or {}).items()}
                retry_after = low_headers.get("retry-after")
                delay = float(retry_after) if retry_after and retry_after.isdigit() else backoff_seconds[min(attempt, len(backoff_seconds) - 1)]
                sleep_fn(min(delay, 10.0))
                last_err = f"HTTP {status}"
                continue
            raise RuntimeError(f"USGS API request failed with HTTP {status}")

        if payload_bytes is None:
            raise RuntimeError(f"USGS API exhausted retries: {last_err}")

        retrieved_at = format_utc(clock())
        payload = json.loads(payload_bytes.decode("utf-8"))
        rows, next_url = parse_usgs_response(payload, retrieved_at=retrieved_at, allow_synthetic=allow_synthetic)
        all_rows.extend(rows)
        pages += 1
        url = next_url

    all_rows.sort(key=lambda r: r["observed_at"])
    return {
        "rows": all_rows,
        "pages": pages,
        "window_start_utc": format_utc(parse_iso_utc(start_utc)),
        "window_end_utc": format_utc(parse_iso_utc(end_utc)),
    }


def check_observation_stale(row: dict[str, Any], *, now_utc: datetime, max_future_skew_s: int = 300) -> dict[str, Any]:
    obs_dt = parse_iso_utc(row["observed_at"])
    age_s = int((now_utc.astimezone(timezone.utc) - obs_dt).total_seconds())
    if age_s < -max_future_skew_s:
        return {"status": "missing_data", "stale": True, "age_seconds": age_s}
    exp_dt = parse_iso_utc(row["expires_at"]) if row.get("expires_at") else obs_dt + timedelta(seconds=USGS_MAX_AGE_SECONDS)
    is_stale = now_utc.astimezone(timezone.utc) > exp_dt or age_s > USGS_MAX_AGE_SECONDS
    return {"status": "stale" if is_stale else "fresh", "stale": is_stale, "age_seconds": max(0, age_s)}


class SqliteObservationArchive:
    """Optional local SQLite archive (kept strictly outside Git) for #141 overlapping import tests."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(str(self.db_path))
        self._conn.execute(
            """
            CREATE TABLE IF NOT EXISTS usgs_observations (
                station TEXT NOT NULL,
                series TEXT NOT NULL,
                observed_at TEXT NOT NULL,
                value_ft REAL,
                approval_status TEXT,
                qualifier TEXT,
                quality TEXT NOT NULL,
                provider_revised_at TEXT NOT NULL,
                first_retrieved_at TEXT NOT NULL,
                last_retrieved_at TEXT NOT NULL,
                PRIMARY KEY (station, series, observed_at)
            )
            """
        )
        self._conn.execute(
            """
            CREATE TABLE IF NOT EXISTS usgs_checkpoints (
                window_key TEXT PRIMARY KEY,
                end_utc TEXT NOT NULL,
                row_count INTEGER NOT NULL,
                updated_at TEXT NOT NULL
            )
            """
        )
        self._conn.commit()

    def close(self) -> None:
        self._conn.close()

    def upsert_rows(self, rows: list[dict[str, Any]]) -> dict[str, int]:
        inserted = 0
        revised = 0
        unchanged = 0
        with self._conn:
            for r in rows:
                obs_at = r["observed_at"]
                val = r["values"]["gage_height_ft_navd88"]
                rev_at = r.get("provider_revised_at") or obs_at
                ret_at = r["retrieved_at"]
                cur = self._conn.execute(
                    "SELECT value_ft, approval_status, qualifier, quality, provider_revised_at FROM usgs_observations WHERE station=? AND series=? AND observed_at=?",
                    (r["station"], r["series"], obs_at),
                ).fetchone()
                if cur is None:
                    self._conn.execute(
                        """
                        INSERT INTO usgs_observations
                        (station, series, observed_at, value_ft, approval_status, qualifier, quality, provider_revised_at, first_retrieved_at, last_retrieved_at)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (r["station"], r["series"], obs_at, val, r.get("approval_status"), r.get("qualifier"), r["quality"], rev_at, ret_at, ret_at),
                    )
                    inserted += 1
                else:
                    old_val, old_app, old_qual, old_q, old_rev = cur
                    if (old_val, old_app, old_qual, old_q) == (val, r.get("approval_status"), r.get("qualifier"), r["quality"]):
                        unchanged += 1
                    elif parse_iso_utc(rev_at) < parse_iso_utc(old_rev):
                        unchanged += 1
                    else:
                        self._conn.execute(
                            """
                            UPDATE usgs_observations
                            SET value_ft=?, approval_status=?, qualifier=?, quality=?, provider_revised_at=?, last_retrieved_at=?
                            WHERE station=? AND series=? AND observed_at=?
                            """,
                            (val, r.get("approval_status"), r.get("qualifier"), r["quality"], rev_at, ret_at, r["station"], r["series"], obs_at),
                        )
                        revised += 1
        return {"inserted": inserted, "revised": revised, "unchanged": unchanged}

    def save_checkpoint(self, window_key: str, end_utc: str, row_count: int, updated_at: str) -> None:
        with self._conn:
            self._conn.execute(
                """
                INSERT INTO usgs_checkpoints (window_key, end_utc, row_count, updated_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(window_key) DO UPDATE SET end_utc=excluded.end_utc, row_count=excluded.row_count, updated_at=excluded.updated_at
                """,
                (window_key, end_utc, row_count, updated_at),
            )

    def get_checkpoint(self, window_key: str) -> str | None:
        row = self._conn.execute(
            "SELECT end_utc FROM usgs_checkpoints WHERE window_key=?", (window_key,)
        ).fetchone()
        return row[0] if row else None

    def count_rows(self) -> int:
        return int(self._conn.execute("SELECT COUNT(*) FROM usgs_observations").fetchone()[0])

    def read_range(self, start_utc: str, end_utc: str) -> list[tuple[str, float | None, str | None]]:
        rows = self._conn.execute(
            "SELECT observed_at, value_ft, approval_status FROM usgs_observations WHERE observed_at > ? AND observed_at <= ? ORDER BY observed_at",
            (start_utc, end_utc),
        ).fetchall()
        return list(rows)
