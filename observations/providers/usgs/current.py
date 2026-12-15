"""USGS MacMillan Pier 10-minute current collector, health emitter, and read handler (#150)."""

from __future__ import annotations

import argparse
import copy
import json
import os
import sys
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Callable

from observations.api.handlers import DatasetPolicy, StoreProviderAdapter
from observations.contract import (
    check_freshness,
    format_utc,
    observation_identity_key,
    parse_utc,
    validate_health_event,
    validate_observation,
)
from products.water.usgs import (
    USGS_ATTRIBUTION,
    USGS_DATUM,
    USGS_MAX_AGE_SECONDS,
    USGS_SERIES_ID,
    USGS_SITE_ID,
    USGS_UNIT,
    fetch_usgs_window,
    format_utc as format_usgs_utc,
    parse_iso_utc,
)

USGS_STATION_SLUG = "usgs-macmillan"
USGS_SENSOR_NAME = "gage_height"
USGS_CURRENT_DATASET = "water.observed-usgs-macmillan"
DEFAULT_CURRENT_EDITION = "2026-12-15.1"
USGS_COLLECTOR_CADENCE_SECONDS = 600
DEFAULT_OVERLAP_MINUTES = 60
MAX_CATCHUP_DAYS = 7


def compute_current_collection_window(
    *,
    now_dt: datetime,
    checkpoint: dict[str, Any] | None,
    overlap_minutes: int = DEFAULT_OVERLAP_MINUTES,
    max_catchup_days: int = MAX_CATCHUP_DAYS,
) -> tuple[str, str]:
    """Compute bounded [start, end] collection window covering overlap plus missed-schedule catch-up."""
    if overlap_minutes < 6 or overlap_minutes > 1440:
        raise ValueError(f"overlap_minutes must be in [6, 1440], got {overlap_minutes}")
    end_utc = format_usgs_utc(now_dt)
    overlap_start = now_dt - timedelta(minutes=overlap_minutes)
    earliest_allowed = now_dt - timedelta(days=max_catchup_days)

    candidate_start = overlap_start
    if checkpoint:
        anchor = checkpoint.get("last_observed_at") or checkpoint.get("window_end_utc")
        if anchor:
            anchor_dt = parse_iso_utc(str(anchor)) - timedelta(minutes=overlap_minutes)
            if anchor_dt < candidate_start:
                candidate_start = max(anchor_dt, earliest_allowed)

    if candidate_start >= now_dt:
        candidate_start = now_dt - timedelta(minutes=overlap_minutes)
    return format_usgs_utc(candidate_start), end_utc


def validate_current_usgs_rows(
    rows: list[dict[str, Any]],
    *,
    dataset_edition: str = DEFAULT_CURRENT_EDITION,
    allow_synthetic: bool = False,
) -> list[dict[str, Any]]:
    """Validate units (ft NAVD88), identity, and non-synthetic origin before persisting as current."""
    by_key: dict[tuple[str, str, str, str, str, int], dict[str, Any]] = {}
    for raw in rows:
        row = dict(raw)
        if not allow_synthetic and row.get("synthetic") is True:
            raise ValueError("Synthetic observation rejected in live USGS current collector")
        if row.get("station") != USGS_STATION_SLUG or row.get("source") != "usgs":
            raise ValueError(f"Unexpected station/source {row.get('station')}/{row.get('source')}")
        if row.get("series") not in (None, USGS_SERIES_ID):
            raise ValueError(f"Unexpected time_series_id {row.get('series')!r}")
        units = row.get("units") or {}
        if units.get("gage_height_ft_navd88") != USGS_UNIT:
            raise ValueError(f"Unexpected unit {units!r}; expected {USGS_UNIT!r}")
        vref = row.get("vertical_reference") or {}
        if vref.get("datum") != USGS_DATUM or vref.get("units") != USGS_UNIT:
            raise ValueError(f"Unexpected vertical datum {vref!r}; expected {USGS_DATUM}/{USGS_UNIT}")

        row["dataset"] = USGS_CURRENT_DATASET
        row["edition"] = dataset_edition
        row["kind"] = "current"
        row["interval_s"] = 0
        row["window_start_at"] = None
        row["window_end_at"] = None
        row["synthetic"] = bool(allow_synthetic and row.get("synthetic"))
        # Enforce exact 20-minute staleness expiry after observed_at
        obs_dt = parse_utc(row["observed_at"])
        row["expires_at"] = format_utc(obs_dt + timedelta(seconds=USGS_MAX_AGE_SECONDS))

        validate_observation(
            row,
            allow_synthetic=allow_synthetic,
            expected_units={"gage_height_ft_navd88": USGS_UNIT},
        )
        key = observation_identity_key(row)
        prev = by_key.get(key)
        if prev is None or parse_utc(row.get("provider_revised_at") or row["observed_at"]) >= parse_utc(
            prev.get("provider_revised_at") or prev["observed_at"]
        ):
            by_key[key] = row

    return sorted(by_key.values(), key=lambda r: parse_utc(r["observed_at"]))


def build_usgs_health_event(
    *,
    now_dt: datetime,
    latest_entry: dict[str, Any] | None,
    http_status: int | None,
    failure_reason: str | None = None,
    last_success_iso: str | None = None,
    fetch_ok: bool = True,
    checks: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Build schema-valid #145 health event keeping last good observation visible on failure."""
    now_utc = now_dt.astimezone(timezone.utc)
    now_iso = format_usgs_utc(now_utc)
    next_iso = format_usgs_utc(now_utc + timedelta(seconds=USGS_COLLECTOR_CADENCE_SECONDS))

    obs = (latest_entry or {}).get("observation") if latest_entry else None
    source_time = obs["observed_at"] if obs else None
    retrieved_at = obs["retrieved_at"] if obs else None
    rev_at = obs.get("provider_revised_at") if obs else None
    expires_at = obs.get("expires_at") if obs else None

    if obs:
        fresh = check_freshness(
            source_time,
            now=now_utc,
            expires_at=expires_at,
            max_age_seconds=USGS_MAX_AGE_SECONDS,
        )
        age_seconds = fresh["age_seconds"]
        sensor_status = "stale" if fresh["stale"] else "fresh"
    else:
        fresh = {"stale": True, "age_seconds": None}
        age_seconds = None
        sensor_status = "missing"

    if not fetch_ok:
        status = "provider_failure"
        warning = True
        retained_last_good = obs is not None
        eff_last_success = last_success_iso or retrieved_at
    elif obs is None:
        status = "missing_data"
        warning = True
        retained_last_good = False
        eff_last_success = last_success_iso
    elif fresh["stale"]:
        status = "stale"
        warning = True
        retained_last_good = True
        eff_last_success = now_iso
    else:
        status = "fresh"
        warning = False
        retained_last_good = False
        eff_last_success = now_iso

    event = {
        "version": 1,
        "feed_id": USGS_CURRENT_DATASET,
        "dataset": USGS_CURRENT_DATASET,
        "station": USGS_STATION_SLUG,
        "provider": "USGS",
        "data_kind": "observation",
        "synthetic": False,
        "status": status,
        "warning": warning,
        "source_time": source_time,
        "retrieved_at": retrieved_at,
        "provider_revised_at": rev_at,
        "last_attempt": now_iso,
        "last_success": eff_last_success,
        "next_expected_update": next_iso,
        "expires_at": expires_at,
        "age_seconds": age_seconds,
        "max_age_seconds": USGS_MAX_AGE_SECONDS,
        "http_status": http_status,
        "retained_last_good": retained_last_good,
        "sensor_health": {
            USGS_SENSOR_NAME: {
                "status": sensor_status,
                "observed_at": source_time,
                "expires_at": expires_at,
                "age_seconds": age_seconds,
            }
        },
        "failure_reason": failure_reason,
        "affected_consumers": ["water"],
        "checks": dict(checks or {}),
    }
    validate_health_event(event)
    return event


def collect_usgs_current(
    store: Any,
    *,
    now: datetime | None = None,
    overlap_minutes: int = DEFAULT_OVERLAP_MINUTES,
    limit: int = 1000,
    timeout: int = 20,
    max_retries: int = 3,
    backoff_seconds: tuple[float, ...] = (0.5, 1.5, 3.0),
    fetcher: Callable[[str, int], tuple[int, dict[str, str], bytes]] | None = None,
    sleep_fn: Callable[[float], None] = time.sleep,
    job_key: str = "usgs-current",
    owner_id: str = "usgs-current-worker",
    dataset_edition: str = DEFAULT_CURRENT_EDITION,
    allow_synthetic: bool = False,
) -> dict[str, Any]:
    """Fetch bounded overlap window, validate & persist batch before updating latest/checkpoint, and emit #145 health."""
    now_dt = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    checkpoint = store.get_checkpoint(job_key)
    start_utc, end_utc = compute_current_collection_window(
        now_dt=now_dt,
        checkpoint=checkpoint,
        overlap_minutes=overlap_minutes,
    )

    if not store.acquire_lock(job_key, owner_id, ttl_seconds=120, now=now_dt):
        raise RuntimeError(f"Lock held for {job_key}; skipping concurrent collector run")

    prior_latest = store.latest(
        USGS_STATION_SLUG,
        kind="current",
        now=now_dt,
        max_age_seconds=USGS_MAX_AGE_SECONDS,
        sensor=USGS_SENSOR_NAME,
    ).get(USGS_SENSOR_NAME)
    prior_success = checkpoint.get("last_success") if checkpoint else None

    try:
        try:
            fetched = fetch_usgs_window(
                start_utc,
                end_utc,
                limit=limit,
                timeout=timeout,
                max_retries=max_retries,
                backoff_seconds=backoff_seconds,
                fetcher=fetcher,
                sleep_fn=sleep_fn,
                now_fn=lambda: now_dt,
                allow_synthetic=allow_synthetic,
            )
        except Exception as exc:
            health_event = build_usgs_health_event(
                now_dt=now_dt,
                latest_entry=prior_latest,
                http_status=getattr(exc, "code", None),
                failure_reason=f"USGS upstream fetch error: {exc}",
                last_success_iso=prior_success,
                fetch_ok=False,
                checks={"upstream_ok": False, "window_start_utc": start_utc, "window_end_utc": end_utc},
            )
            store.record_health_event(health_event)
            return {
                "job_key": job_key,
                "ok": False,
                "status": health_event["status"],
                "window_start_utc": start_utc,
                "window_end_utc": end_utc,
                "inserted": 0,
                "revised": 0,
                "unchanged": 0,
                "latest": prior_latest,
                "health_event": health_event,
                "error": str(exc),
            }

        raw_rows = fetched.get("rows") or []
        if not raw_rows:
            health_event = build_usgs_health_event(
                now_dt=now_dt,
                latest_entry=prior_latest,
                http_status=200,
                failure_reason=f"USGS returned 0 observations in window {start_utc}..{end_utc}",
                last_success_iso=prior_success,
                fetch_ok=True,
                checks={"upstream_ok": True, "empty_window": True, "window_start_utc": start_utc, "window_end_utc": end_utc},
            )
            store.record_health_event(health_event)
            # If we had a prior observation, mark status provider_failure/stale while retaining last good timestamp
            if prior_latest is not None:
                return {
                    "job_key": job_key,
                    "ok": False,
                    "status": "missing_data",
                    "window_start_utc": start_utc,
                    "window_end_utc": end_utc,
                    "inserted": 0,
                    "revised": 0,
                    "unchanged": 0,
                    "latest": prior_latest,
                    "health_event": health_event,
                    "error": health_event["failure_reason"],
                }
            return {
                "job_key": job_key,
                "ok": False,
                "status": health_event["status"],
                "window_start_utc": start_utc,
                "window_end_utc": end_utc,
                "inserted": 0,
                "revised": 0,
                "unchanged": 0,
                "latest": None,
                "health_event": health_event,
                "error": health_event["failure_reason"],
            }

        try:
            validated_rows = validate_current_usgs_rows(
                raw_rows,
                dataset_edition=dataset_edition,
                allow_synthetic=allow_synthetic,
            )
        except Exception as exc:
            health_event = build_usgs_health_event(
                now_dt=now_dt,
                latest_entry=prior_latest,
                http_status=200,
                failure_reason=f"USGS validation failed: {exc}",
                last_success_iso=prior_success,
                fetch_ok=False,
                checks={"upstream_ok": False, "validation_ok": False},
            )
            store.record_health_event(health_event)
            raise

        # Persist batch FIRST, before advancing checkpoint or evaluating /latest
        put_res = store.put_batch(
            validated_rows,
            expected_units={"gage_height_ft_navd88": USGS_UNIT},
        )
        current_latest = store.latest(
            USGS_STATION_SLUG,
            kind="current",
            now=now_dt,
            max_age_seconds=USGS_MAX_AGE_SECONDS,
            sensor=USGS_SENSOR_NAME,
        ).get(USGS_SENSOR_NAME)

        latest_obs_iso = current_latest["observation"]["observed_at"] if current_latest else validated_rows[-1]["observed_at"]
        fresh = check_freshness(
            latest_obs_iso,
            now=now_dt,
            expires_at=current_latest["observation"].get("expires_at") if current_latest else None,
            max_age_seconds=USGS_MAX_AGE_SECONDS,
        )
        health_event = build_usgs_health_event(
            now_dt=now_dt,
            latest_entry=current_latest,
            http_status=200,
            failure_reason=(
                f"Latest USGS reading {latest_obs_iso} exceeded {USGS_MAX_AGE_SECONDS}s freshness window"
                if fresh["stale"]
                else None
            ),
            last_success_iso=format_usgs_utc(now_dt),
            fetch_ok=True,
            checks={
                "upstream_ok": True,
                "validation_ok": True,
                "stale_on_http_200": fresh["stale"],
                "pages": fetched["pages"],
                "fetched_rows": len(validated_rows),
            },
        )
        store.record_health_event(health_event)
        store.set_checkpoint(
            job_key,
            {
                "job_key": job_key,
                "window_start_utc": start_utc,
                "window_end_utc": end_utc,
                "last_observed_at": latest_obs_iso,
                "last_success": format_usgs_utc(now_dt),
                "rows_fetched": len(validated_rows),
            },
        )
        return {
            "job_key": job_key,
            "ok": True,
            "status": health_event["status"],
            "window_start_utc": start_utc,
            "window_end_utc": end_utc,
            "inserted": put_res["inserted"],
            "revised": put_res["revised"],
            "unchanged": put_res["unchanged"],
            "latest": current_latest,
            "health_event": health_event,
        }
    finally:
        store.release_lock(job_key, owner_id)


def default_usgs_station_meta(
    *,
    edition: str = DEFAULT_CURRENT_EDITION,
    status: str = "candidate",
    access: str = "public",
    dataset_links: dict[str, str | None] | None = None,
    synthetic: bool = False,
) -> dict[str, Any]:
    """Station metadata document matching observations/schema/station.schema.json."""
    links = dataset_links or {
        "self": f"/v1/environment/stations/{USGS_STATION_SLUG}",
        "latest": f"/v1/environment/stations/{USGS_STATION_SLUG}/latest" if status == "approved" else None,
        "history": None,
        "summaries": None,
        "exports": None,
    }
    links.setdefault("self", f"/v1/environment/stations/{USGS_STATION_SLUG}")
    links.setdefault("catalog_record", f"products/water/records/water.station-usgs-macmillan/{edition}.json")
    return {
        "version": 1,
        "station": USGS_STATION_SLUG,
        "title": "MacMillan Pier Tide Gauge (USGS-420259070105600)",
        "provider": "U.S. Geological Survey (USGS)",
        "steward": "Town of Provincetown Harbormaster",
        "dataset": USGS_CURRENT_DATASET,
        "edition": edition,
        "access": access,
        "status": status,
        "synthetic": synthetic,
        "location": {
            "crs": "EPSG:4326",
            "latitude": 42.04972222222222,
            "longitude": -70.18222222222222,
            "place": "MacMillan Pier, Provincetown Harbor, MA",
        },
        "vertical_datum": {
            "datum": USGS_DATUM,
            "epoch": "1988",
            "units": USGS_UNIT,
            "positive": "up",
            "gage_zero_altitude": 0.0,
        },
        "attribution": USGS_ATTRIBUTION,
        "sensors": [
            {
                "sensor": USGS_SENSOR_NAME,
                "measures": ["gage_height_ft_navd88"],
                "units": {"gage_height_ft_navd88": USGS_UNIT},
                "cadence_seconds": 360,
                "max_age_seconds": USGS_MAX_AGE_SECONDS,
                "permitted_fields": ["gage_height_ft_navd88", "approval_status", "qualifier"],
            }
        ],
        "links": links,
        "limitations": [
            "Native feet NAVD88 only; excluded from NOAA MLLW conversion and NWS flood thresholds."
        ],
    }


class UsgsCurrentHandler(StoreProviderAdapter):
    """Read-only #144 adapter serving /latest exclusively from Town PostgreSQL/memory storage (0 upstream calls)."""

    def __init__(
        self,
        store: Any,
        *,
        edition: str = DEFAULT_CURRENT_EDITION,
        status: str = "approved",
        access: str = "public",
        station_meta: dict[str, Any] | None = None,
        dataset_policies: dict[str, DatasetPolicy] | None = None,
    ) -> None:
        meta = station_meta or default_usgs_station_meta(edition=edition, status=status, access=access)
        policies = dataset_policies or {
            USGS_CURRENT_DATASET: DatasetPolicy(
                dataset_id=USGS_CURRENT_DATASET,
                edition=edition,
                station=USGS_STATION_SLUG,
                kind="observed",
                status=status,
                access=access,
                allowed_fields=("gage_height_ft_navd88",),
                max_age_seconds=USGS_MAX_AGE_SECONDS,
                cadence_seconds=360,
            )
        }
        super().__init__(
            store,
            station_meta=meta,
            dataset_policies=policies,
            allow_synthetic=(getattr(store, "mode", "live") == "test"),
            expected_step_seconds=360,
        )


def register_usgs_api_station(
    api: Any,
    store: Any,
    *,
    edition: str = DEFAULT_CURRENT_EDITION,
    status: str = "approved",
    access: str = "public",
    extra_policies: list[DatasetPolicy] | None = None,
    extra_role_map: dict[str, str] | None = None,
) -> UsgsCurrentHandler:
    """Register usgs-macmillan station metadata, policies, and store-backed handler onto ObservationAPI (#144)."""
    observed_policy = DatasetPolicy(
        dataset_id=USGS_CURRENT_DATASET,
        edition=edition,
        station=USGS_STATION_SLUG,
        kind="observed",
        status=status,
        access=access,
        allowed_fields=("gage_height_ft_navd88",),
        max_age_seconds=USGS_MAX_AGE_SECONDS,
        cadence_seconds=360,
    )
    policies = [observed_policy, *(extra_policies or [])]
    policy_map = {p.dataset_id: p for p in policies}
    role_map = {"latest": USGS_CURRENT_DATASET, **(extra_role_map or {})}
    links = {
        role: (
            f"/v1/environment/stations/{USGS_STATION_SLUG}/{role}"
            if policy_map[did].status == "approved" and policy_map[did].access == "public"
            else None
        )
        for role, did in role_map.items()
    }
    meta = default_usgs_station_meta(edition=edition, status=status, access=access, dataset_links=links)
    handler = UsgsCurrentHandler(store, edition=edition, status=status, access=access, station_meta=meta, dataset_policies=policy_map)
    api.register_provider(meta, adapter=handler, policies=policies, role_map=role_map)
    return handler


def register_usgs_current_job(
    register_fn: Callable[[str, Callable[[dict[str, Any]], dict[str, Any]]], None],
    *,
    store_factory: Callable[[dict[str, Any]], Any] | None = None,
) -> None:
    """Register the usgs-current scheduled handler compatible with deploy/railway/observations/job_runner.py."""

    def _handler(ctx: dict[str, Any]) -> dict[str, Any]:
        if ctx.get("mode") == "fixture":
            return {
                "status": "ok",
                "job": "usgs-current",
                "provider": "usgs",
                "mode": "fixture",
                "catchup_count": len(ctx.get("catchup_windows") or []),
            }
        dsn = os.environ.get("OBS_DB_WRITE_URL") or os.environ.get("DATABASE_URL")
        if store_factory is not None:
            store = store_factory(ctx)
        elif dsn:
            from observations.storage.pg_store import PostgresObservationStore

            store = PostgresObservationStore(dsn, mode="live")
        else:
            raise ValueError("usgs-current live run requires OBS_DB_WRITE_URL, DATABASE_URL, or store_factory")
        now_dt = parse_iso_utc(ctx["now_utc"]) if ctx.get("now_utc") else None
        res = collect_usgs_current(store, now=now_dt)
        return {
            "status": "ok" if res["ok"] else res["status"],
            "job": "usgs-current",
            "provider": "usgs",
            "mode": "live",
            "inserted": res["inserted"],
            "revised": res["revised"],
            "unchanged": res["unchanged"],
            "health_status": res["health_event"]["status"],
        }

    register_fn("usgs-current", _handler)


def _open_store(dsn: str | None) -> Any:
    if dsn:
        from observations.storage.pg_store import PostgresObservationStore

        return PostgresObservationStore(dsn, mode="live")
    from observations.storage.memory_store import MemoryObservationArchiveStore

    return MemoryObservationArchiveStore(mode="live")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="USGS MacMillan Pier 10-minute current collector (#150)")
    parser.add_argument("--dsn", default=os.environ.get("OBS_DB_WRITE_URL") or os.environ.get("DATABASE_URL"))
    parser.add_argument("--overlap-minutes", type=int, default=DEFAULT_OVERLAP_MINUTES)
    parser.add_argument("--fixture", action="store_true", help="Run offline check without fetching USGS")
    args = parser.parse_args(argv)

    if args.fixture:
        print(json.dumps({"job": "usgs-current", "mode": "fixture", "status": "ok", "station": USGS_STATION_SLUG}))
        return 0

    store = _open_store(args.dsn)
    try:
        res = collect_usgs_current(store, overlap_minutes=args.overlap_minutes)
        printable = {
            "job_key": res["job_key"],
            "ok": res["ok"],
            "status": res["status"],
            "window_start_utc": res["window_start_utc"],
            "window_end_utc": res["window_end_utc"],
            "inserted": res["inserted"],
            "revised": res["revised"],
            "unchanged": res["unchanged"],
            "health_event": res["health_event"],
        }
        print(json.dumps(printable, indent=2))
        return 0 if res["ok"] else 1
    finally:
        close_fn = getattr(store, "close", None)
        if callable(close_fn):
            close_fn()


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
