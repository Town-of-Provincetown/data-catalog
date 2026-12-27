"""Collect forecast runs and score them: ``python -B -m observations.water_forecast.worker --current``.

--current    every 10 minutes. Stores a new run and scores high tides as they settle.
--reconcile  nightly. Fills runs that --current missed, and rescores the last 10 days.
--backfill   once. Loads and scores every archived run since June 2017. Safe to run again.
"""

from __future__ import annotations

import argparse
import json
import os
from datetime import datetime, timedelta, timezone

from . import sources
from .model import PEAK_WINDOW, RECENT_AGE, SETTLE, forecast_high, observed_high, recent_miss
from .store import ForecastRunStore

ARCHIVE_START = datetime(2017, 6, 1, tzinfo=timezone.utc)
CURRENT_LOOKBACK = timedelta(days=3)
RECONCILE_LOOKBACK = timedelta(days=10)
NEXT_HIGH = timedelta(hours=12, minutes=10)  # High tides are never closer together than this.
LIVE_WITHIN = timedelta(hours=3)


def score(store: ForecastRunStore, start: datetime, now: datetime, get: sources.Fetch) -> int:
    """Store the observed level of each settled high tide and what each run said it would be."""
    highs = [h for h in sources.predicted_highs(start, now, get) if h[0] + SETTLE <= now]
    if not highs:
        return 0
    readings, provisional = sources.gauge_readings(highs[0][0] - PEAK_WINDOW, highs[-1][0] + PEAK_WINDOW + timedelta(minutes=1), get)
    observed = []
    for at, tide_ft in highs:
        peak = observed_high(readings, at)
        observed.append((at, tide_ft, peak, peak is None or peak.at in provisional))
    store.save_highs(observed, checked_at=now)

    scores = []
    for run in store.runs(highs[0][0], highs[-1][0]):
        first, last = run.points[0][0], run.points[-1][0]
        for at, _ in highs:
            if first <= at <= last and at - run.issued_at >= timedelta(hours=1):
                value = forecast_high(run.points, at)
                if value is not None:
                    scores.append((at, run.issued_at, run.content_hash, value))
    store.save_scores(scores)
    return len(scores)


def set_recent_misses(store: ForecastRunStore, start: datetime, now: datetime) -> int:
    pending = store.runs_without_recent_miss(start)
    if not pending:
        return 0
    misses = store.misses(pending[0][0] - RECENT_AGE)
    rows, first = [], 0
    for issued_at, digest, source in pending:
        while first < len(misses) and misses[first].high_at <= issued_at - RECENT_AGE:
            first += 1
        last = first
        while last < len(misses) and misses[last].high_at + SETTLE <= issued_at:
            last += 1
        value = recent_miss(misses[first:last], issued_at)
        if value is not None:
            rows.append((value, source == "nwps" and now - issued_at <= LIVE_WITHIN, issued_at, digest))
    store.set_recent_misses(rows)
    return len(rows)


def current(store: ForecastRunStore, now: datetime, get: sources.Fetch = sources.fetch) -> dict[str, int]:
    run = sources.current_run(get)
    added = store.add_runs(dict([run]), source="nwps", retrieved_at=now) if run else 0
    newest = store.newest_observed_high()
    scored = 0
    # Skip the gauge and tide table requests while nothing can have changed.
    if newest is None or now >= newest + NEXT_HIGH + SETTLE:
        scored = score(store, now - CURRENT_LOOKBACK, now, get)
    return {"runs_added": added, "scores": scored, "recent_misses": set_recent_misses(store, now - CURRENT_LOOKBACK, now)}


def catch_up(store: ForecastRunStore, start: datetime, now: datetime, get: sources.Fetch = sources.fetch) -> dict[str, int]:
    added = store.add_runs(sources.archived_runs(start, now, get), source="iem", retrieved_at=now)
    scored = score(store, start, now, get)
    return {"runs_added": added, "scores": scored, "recent_misses": set_recent_misses(store, start, now)}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Collect and score NWPS water level forecast runs")
    mode = parser.add_mutually_exclusive_group(required=True)
    for name in ("current", "reconcile", "backfill"):
        mode.add_argument(f"--{name}", action="store_true")
    args = parser.parse_args(argv)
    dsn = os.environ.get("OBS_DB_WRITE_URL")
    if not dsn:
        raise SystemExit("OBS_DB_WRITE_URL is required")
    store, now = ForecastRunStore(dsn), datetime.now(timezone.utc)
    if args.current:
        result = current(store, now)
    else:
        result = catch_up(store, now - RECONCILE_LOOKBACK if args.reconcile else ARCHIVE_START, now)
    print(json.dumps(result))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
