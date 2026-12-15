"""USGS MacMillan Pier daily observed summaries aggregator & invalidation rebuilder (#151)."""

from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import date, datetime, time as dt_time, timedelta, timezone
from typing import Any, Callable
from zoneinfo import ZoneInfo

from observations.contract import format_utc, parse_utc, validate_summary
from products.water.usgs import USGS_ATTRIBUTION, USGS_DATUM, USGS_SITE_ID, USGS_UNIT

EASTERN_TZ = ZoneInfo("America/New_York")
USGS_STATION_SLUG = "usgs-macmillan"
USGS_SENSOR_NAME = "gage_height"
USGS_SUMMARY_DATASET = "water.summary-usgs-macmillan"
DEFAULT_SUMMARY_EDITION = "2026-12-15.1"
DEFAULT_CALCULATION_VERSION = "usgs-daily-v1"
DEFAULT_WITHHOLD_MIN_COVERAGE = 0.5
LEGACY_STEP_SECONDS = 900
CURRENT_STEP_SECONDS = 360
CADENCE_SHIFT_UTC = "2026-10-27T19:06:00Z"


def eastern_day_utc_bounds(eastern_day: date | str) -> tuple[str, datetime, datetime]:
    """Return (YYYY-MM-DD, start_utc_dt, end_utc_dt) handling 23h/24h/25h America/New_York DST days."""
    d = date.fromisoformat(eastern_day) if isinstance(eastern_day, str) else eastern_day
    start_et = datetime.combine(d, dt_time(0, 0), tzinfo=EASTERN_TZ)
    end_et = datetime.combine(d + timedelta(days=1), dt_time(0, 0), tzinfo=EASTERN_TZ)
    return d.isoformat(), start_et.astimezone(timezone.utc), end_et.astimezone(timezone.utc)


def expected_cadence_for_day(
    start_utc_dt: datetime,
    end_utc_dt: datetime,
) -> dict[str, Any]:
    """Compute exact expected observation count and cadence metadata for an Eastern calendar day."""
    shift_dt = parse_utc(CADENCE_SHIFT_UTC)
    total_seconds = int((end_utc_dt - start_utc_dt).total_seconds())

    if end_utc_dt <= shift_dt:
        cadence_s = LEGACY_STEP_SECONDS
        expected = total_seconds // LEGACY_STEP_SECONDS
        transition = None
    elif start_utc_dt >= shift_dt:
        cadence_s = CURRENT_STEP_SECONDS
        expected = total_seconds // CURRENT_STEP_SECONDS
        transition = None
    else:
        pre_s = int((shift_dt - start_utc_dt).total_seconds())
        post_s = int((end_utc_dt - shift_dt).total_seconds())
        expected = (pre_s // LEGACY_STEP_SECONDS) + (post_s // CURRENT_STEP_SECONDS)
        cadence_s = CURRENT_STEP_SECONDS
        transition = {
            "from_step_seconds": LEGACY_STEP_SECONDS,
            "to_step_seconds": CURRENT_STEP_SECONDS,
            "transition_utc": CADENCE_SHIFT_UTC,
        }

    return {
        "duration_hours": round(total_seconds / 3600.0, 2),
        "cadence_seconds": cadence_s,
        "expected_count": expected,
        "cadence_transition": transition,
    }


def _detect_day_gaps(
    observed_dts: list[datetime],
    start_utc_dt: datetime,
    end_utc_dt: datetime,
) -> list[dict[str, Any]]:
    shift_dt = parse_utc(CADENCE_SHIFT_UTC)
    gaps: list[dict[str, Any]] = []
    if not observed_dts:
        return [
            {
                "start_utc": format_utc(start_utc_dt),
                "end_utc": format_utc(end_utc_dt),
                "gap_seconds": int((end_utc_dt - start_utc_dt).total_seconds()),
                "missing_intervals": expected_cadence_for_day(start_utc_dt, end_utc_dt)["expected_count"],
            }
        ]

    def _step_at(dt: datetime) -> int:
        return CURRENT_STEP_SECONDS if dt >= shift_dt else LEGACY_STEP_SECONDS

    head_delta = int((observed_dts[0] - start_utc_dt).total_seconds())
    head_step = _step_at(observed_dts[0])
    if head_delta >= head_step:
        gaps.append(
            {
                "start_utc": format_utc(start_utc_dt),
                "end_utc": format_utc(observed_dts[0]),
                "gap_seconds": head_delta,
                "missing_intervals": head_delta // head_step,
            }
        )

    for prev_dt, cur_dt in zip(observed_dts, observed_dts[1:]):
        delta = int((cur_dt - prev_dt).total_seconds())
        step = _step_at(cur_dt)
        if delta > step:
            gaps.append(
                {
                    "start_utc": format_utc(prev_dt),
                    "end_utc": format_utc(cur_dt),
                    "gap_seconds": delta,
                    "missing_intervals": max(1, (delta // step) - 1),
                }
            )

    tail_delta = int((end_utc_dt - observed_dts[-1]).total_seconds())
    tail_step = _step_at(observed_dts[-1])
    if tail_delta > tail_step:
        gaps.append(
            {
                "start_utc": format_utc(observed_dts[-1]),
                "end_utc": format_utc(end_utc_dt),
                "gap_seconds": tail_delta,
                "missing_intervals": max(1, (tail_delta // tail_step) - 1),
            }
        )

    return gaps


def compute_daily_usgs_summary(
    rows: list[dict[str, Any]],
    *,
    eastern_date: date | str,
    history_edition: str,
    summary_edition: str = DEFAULT_SUMMARY_EDITION,
    calculation_version: str = DEFAULT_CALCULATION_VERSION,
    withhold_min_coverage: float = DEFAULT_WITHHOLD_MIN_COVERAGE,
    allow_synthetic: bool = False,
) -> dict[str, Any]:
    """Compute one daily America/New_York USGS observed extrema/range summary strictly separate from astronomical tides & flood thresholds."""
    if not (0.0 < withhold_min_coverage <= 1.0):
        raise ValueError(f"withhold_min_coverage must be in (0, 1], got {withhold_min_coverage}")
    day_label, start_dt, end_dt = eastern_day_utc_bounds(eastern_date)
    cad_meta = expected_cadence_for_day(start_dt, end_dt)
    expected_count = cad_meta["expected_count"]

    # Deduplicate by UTC timestamp keeping highest revision_id among accepted non-withdrawn observations
    accepted_by_ts: dict[datetime, tuple[float, str, str | None, int, bool]] = {}
    withdrawn_in_day = 0
    for r in rows:
        if r.get("station") != USGS_STATION_SLUG or r.get("source") != "usgs":
            continue
        if not allow_synthetic and r.get("synthetic") is True:
            raise ValueError("Synthetic observation rejected in live USGS summary computation")
        obs_dt = parse_utc(r["observed_at"])
        if not (start_dt <= obs_dt < end_dt):
            continue
        if r.get("withdrawn") or r.get("quality") == "withdrawn":
            withdrawn_in_day += 1
            continue
        val = (r.get("values") or {}).get("gage_height_ft_navd88")
        units = (r.get("units") or {}).get("gage_height_ft_navd88")
        if units is not None and units != USGS_UNIT:
            raise ValueError(f"Unexpected unit {units!r} in USGS summary input; expected {USGS_UNIT!r}")
        if val is None:
            continue
        val_f = float(val)
        qual = str(r.get("quality") or "unknown").lower()
        app_status = r.get("approval_status")
        rev_num = int(r.get("revision_id") or 1)
        prev = accepted_by_ts.get(obs_dt)
        if prev is None or rev_num >= prev[3]:
            accepted_by_ts[obs_dt] = (val_f, qual, app_status, rev_num, bool(r.get("synthetic", False)))

    ordered = sorted(accepted_by_ts.items(), key=lambda item: item[0])
    observed_dts = [dt for dt, _ in ordered]
    observed_count = len(ordered)
    coverage_ratio = round(observed_count / expected_count, 6) if expected_count > 0 else 0.0
    gaps = _detect_day_gaps(observed_dts, start_dt, end_dt)
    has_gaps = bool(gaps) or observed_count < expected_count

    provisional_count = sum(
        1
        for _, (_v, q, app, _rev, _syn) in ordered
        if q == "provisional" or str(app or "").lower() == "provisional"
    )
    approved_count = sum(
        1
        for _, (_v, q, app, _rev, _syn) in ordered
        if q == "approved" or str(app or "").lower() == "approved"
    )
    max_rev_id = max((meta[3] for _, meta in ordered), default=0)
    includes_provisional = provisional_count > 0
    any_synthetic = any(meta[4] for _, meta in ordered)

    if observed_count == 0:
        withheld = True
        withheld_reason: str | None = "empty_day: 0 valid USGS readings in calendar day"
    elif coverage_ratio < withhold_min_coverage:
        withheld = True
        withheld_reason = (
            f"insufficient_coverage: {observed_count}/{expected_count} samples "
            f"(coverage_ratio={coverage_ratio:.3f} < {withhold_min_coverage:.2f})"
        )
    else:
        withheld = False
        withheld_reason = None

    if withheld:
        metrics: dict[str, Any] = {
            "max_ft_navd88": None,
            "max_observed_at_utc": None,
            "max_ties_utc": [],
            "min_ft_navd88": None,
            "min_observed_at_utc": None,
            "min_ties_utc": [],
            "observed_range_ft": None,
            "extremum_kind": "observed_sample_extrema",
            "extremum_note": (
                "Observed daily extrema withheld due to missing/insufficient coverage; "
                "never filled or substituted with astronomical predictions, forecasts, or NOAA flood thresholds."
            ),
        }
        quality = "withheld"
    else:
        vals = [meta[0] for _, meta in ordered]
        max_v = max(vals)
        min_v = min(vals)
        max_ties = [format_utc(dt) for dt, meta in ordered if meta[0] == max_v]
        min_ties = [format_utc(dt) for dt, meta in ordered if meta[0] == min_v]
        metrics = {
            "max_ft_navd88": round(max_v, 4),
            "max_observed_at_utc": max_ties[0],
            "max_ties_utc": max_ties,
            "min_ft_navd88": round(min_v, 4),
            "min_observed_at_utc": min_ties[0],
            "min_ties_utc": min_ties,
            "observed_range_ft": round(max_v - min_v, 4),
            "extremum_kind": "observed_sample_extrema",
            "extremum_note": (
                "Discrete observed gauge sample highs/lows in native ft NAVD88 (ties broken by earliest UTC timestamp). "
                "Distinct from NOAA astronomical tide peaks, marine forecasts, and MLLW NWS flood thresholds."
            ),
        }
        if includes_provisional:
            quality = "provisional"
        elif has_gaps:
            quality = "partial"
        else:
            quality = "ok"

    summary = {
        "version": 1,
        "dataset": USGS_SUMMARY_DATASET,
        "edition": summary_edition,
        "parent_edition": history_edition,
        "calculation_version": calculation_version,
        "station": USGS_STATION_SLUG,
        "source": "usgs",
        "period_kind": "daily",
        "period_label_eastern": day_label,
        "window_start_utc": format_utc(start_dt),
        "window_end_utc": format_utc(end_dt),
        "metrics": metrics,
        "units": {
            "max_ft_navd88": USGS_UNIT,
            "min_ft_navd88": USGS_UNIT,
            "observed_range_ft": USGS_UNIT,
        },
        "vertical_reference": {
            "datum": USGS_DATUM,
            "epoch": "1988",
            "units": USGS_UNIT,
            "positive": "up",
        },
        "coverage": {
            "timezone": "America/New_York",
            "duration_hours": cad_meta["duration_hours"],
            "cadence_seconds": cad_meta["cadence_seconds"],
            "cadence_transition": cad_meta["cadence_transition"],
            "expected_count": expected_count,
            "observed_count": observed_count,
            "withdrawn_count": withdrawn_in_day,
            "coverage_ratio": coverage_ratio,
            "has_gaps": has_gaps,
            "withhold_min_coverage": withhold_min_coverage,
        },
        "gaps": gaps,
        "quality": quality,
        "input_revisions": {
            "site_id": USGS_SITE_ID,
            "history_dataset": "water.history-usgs-macmillan",
            "history_edition": history_edition,
            "accepted_observations": observed_count,
            "approved_count": approved_count,
            "provisional_count": provisional_count,
            "includes_provisional": includes_provisional,
            "max_revision_id": max_rev_id,
        },
        "withheld": withheld,
        "withheld_reason": withheld_reason,
        "synthetic": any_synthetic,
        "attribution": USGS_ATTRIBUTION,
    }
    validate_summary(summary, allow_synthetic=(allow_synthetic or any_synthetic))
    return summary


def _read_day_rows_paginated(
    store: Any,
    *,
    start_dt: datetime,
    end_dt: datetime,
    page_size: int = 500,
) -> list[dict[str, Any]]:
    """Read archive (and fallback current if archive absent) rows reproducibly using paginated store.range calls."""
    q_start = format_utc(start_dt - timedelta(seconds=1))
    q_end = format_utc(end_dt)

    def _paginate(kind: str) -> list[dict[str, Any]]:
        collected: list[dict[str, Any]] = []
        cursor = None
        while True:
            page = store.range(
                station=USGS_STATION_SLUG,
                start=q_start,
                end=q_end,
                kind=kind,
                sensor=USGS_SENSOR_NAME,
                cursor=cursor,
                limit=page_size,
                include_withdrawn=True,
            )
            for row in page["rows"]:
                obs_dt = parse_utc(row["observed_at"])
                if start_dt <= obs_dt < end_dt:
                    collected.append(row)
            cursor = page.get("next_cursor")
            if not cursor:
                break
        return collected

    archive_rows = _paginate("archive")
    if archive_rows:
        return archive_rows
    return _paginate("current")


def rebuild_usgs_summaries(
    store: Any,
    *,
    start_date: date | str,
    end_date: date | str,
    history_edition: str,
    summary_edition: str = DEFAULT_SUMMARY_EDITION,
    calculation_version: str = DEFAULT_CALCULATION_VERSION,
    page_size: int = 500,
    withhold_min_coverage: float = DEFAULT_WITHHOLD_MIN_COVERAGE,
    allow_synthetic: bool = False,
) -> list[dict[str, Any]]:
    """Compute and store reproducible daily USGS summaries for every Eastern date in [start_date, end_date]."""
    d_start = date.fromisoformat(start_date) if isinstance(start_date, str) else start_date
    d_end = date.fromisoformat(end_date) if isinstance(end_date, str) else end_date
    if d_end < d_start:
        raise ValueError(f"end_date ({d_end}) must be >= start_date ({d_start})")

    results: list[dict[str, Any]] = []
    cur = d_start
    while cur <= d_end:
        day_label, s_dt, e_dt = eastern_day_utc_bounds(cur)
        rows = _read_day_rows_paginated(store, start_dt=s_dt, end_dt=e_dt, page_size=page_size)
        summary = compute_daily_usgs_summary(
            rows,
            eastern_date=day_label,
            history_edition=history_edition,
            summary_edition=summary_edition,
            calculation_version=calculation_version,
            withhold_min_coverage=withhold_min_coverage,
            allow_synthetic=allow_synthetic,
        )
        store.put_summary(summary)
        results.append(summary)
        cur += timedelta(days=1)
    return results


def rebuild_pending_invalidations(
    store: Any,
    *,
    history_edition: str,
    summary_edition: str = DEFAULT_SUMMARY_EDITION,
    calculation_version: str = DEFAULT_CALCULATION_VERSION,
    page_size: int = 500,
    withhold_min_coverage: float = DEFAULT_WITHHOLD_MIN_COVERAGE,
    allow_synthetic: bool = False,
) -> dict[str, Any]:
    """Rebuild affected America/New_York days whenever backfill corrections or late approvals invalidate spans."""
    pending = store.pending_invalidations(station=USGS_STATION_SLUG, source="usgs")
    if not pending:
        return {"invalidation_ids": [], "dates_rebuilt": [], "summaries_written": 0}

    affected_dates: set[date] = set()
    inv_ids: list[int] = []
    for inv in pending:
        inv_ids.append(int(inv["invalidation_id"]))
        min_d = parse_utc(inv["min_observed_at"]).astimezone(EASTERN_TZ).date()
        max_d = parse_utc(inv["max_observed_at"]).astimezone(EASTERN_TZ).date()
        cur = min_d
        while cur <= max_d:
            affected_dates.add(cur)
            cur += timedelta(days=1)

    rebuilt_labels: list[str] = []
    for d in sorted(affected_dates):
        day_label, s_dt, e_dt = eastern_day_utc_bounds(d)
        rows = _read_day_rows_paginated(store, start_dt=s_dt, end_dt=e_dt, page_size=page_size)
        summary = compute_daily_usgs_summary(
            rows,
            eastern_date=day_label,
            history_edition=history_edition,
            summary_edition=summary_edition,
            calculation_version=calculation_version,
            withhold_min_coverage=withhold_min_coverage,
            allow_synthetic=allow_synthetic,
        )
        store.put_summary(summary)
        rebuilt_labels.append(day_label)

    processed = store.mark_invalidated(inv_ids)
    return {
        "invalidation_ids": inv_ids,
        "marked_processed": processed,
        "dates_rebuilt": rebuilt_labels,
        "summaries_written": len(rebuilt_labels),
    }


def register_usgs_summaries_job(
    register_fn: Callable[[str, Callable[[dict[str, Any]], dict[str, Any]]], None],
    *,
    store_factory: Callable[[dict[str, Any]], Any] | None = None,
    history_edition: str = DEFAULT_SUMMARY_EDITION,
) -> None:
    """Register summaries-nightly handler with deploy/railway/observations/job_runner.py."""

    def _handler(ctx: dict[str, Any]) -> dict[str, Any]:
        if ctx.get("mode") == "fixture":
            return {"status": "ok", "job": "summaries-nightly", "provider": "shared", "mode": "fixture"}
        dsn = os.environ.get("OBS_DB_WRITE_URL") or os.environ.get("DATABASE_URL")
        if store_factory is not None:
            store = store_factory(ctx)
        elif dsn:
            from observations.storage.pg_store import PostgresObservationStore

            store = PostgresObservationStore(dsn, mode="live")
        else:
            raise ValueError("summaries-nightly requires OBS_DB_WRITE_URL, DATABASE_URL, or store_factory")
        inv_res = rebuild_pending_invalidations(store, history_edition=history_edition)
        now_et_date = datetime.now(timezone.utc).astimezone(EASTERN_TZ).date()
        recent = rebuild_usgs_summaries(
            store,
            start_date=now_et_date - timedelta(days=2),
            end_date=now_et_date,
            history_edition=history_edition,
        )
        return {
            "status": "ok",
            "job": "summaries-nightly",
            "mode": "live",
            "invalidations_processed": inv_res["summaries_written"],
            "recent_days_built": [s["period_label_eastern"] for s in recent],
        }

    register_fn("summaries-nightly", _handler)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="USGS MacMillan Pier daily observed summary builder (#151)")
    parser.add_argument("--dsn", default=os.environ.get("OBS_DB_WRITE_URL") or os.environ.get("DATABASE_URL"))
    parser.add_argument("--history-edition", default=DEFAULT_SUMMARY_EDITION)
    parser.add_argument("--start-date", default=None, help="America/New_York YYYY-MM-DD start date")
    parser.add_argument("--end-date", default=None, help="America/New_York YYYY-MM-DD end date")
    parser.add_argument("--page-size", type=int, default=500)
    parser.add_argument("--rebuild", action="store_true", help="Rebuild pending invalidations + recent 2 days")
    args = parser.parse_args(argv)

    if args.dsn:
        from observations.storage.pg_store import PostgresObservationStore

        store = PostgresObservationStore(args.dsn, mode="live")
    else:
        from observations.storage.memory_store import MemoryObservationArchiveStore

        store = MemoryObservationArchiveStore(mode="live")

    if args.start_date and args.end_date:
        built = rebuild_usgs_summaries(
            store,
            start_date=args.start_date,
            end_date=args.end_date,
            history_edition=args.history_edition,
            page_size=args.page_size,
        )
        print(json.dumps({"built_count": len(built), "summaries": built}, indent=2))
        return 0

    inv = rebuild_pending_invalidations(store, history_edition=args.history_edition, page_size=args.page_size)
    print(json.dumps(inv, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
