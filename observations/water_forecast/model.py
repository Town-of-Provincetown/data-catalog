"""Score forecast runs at high tide and work out the Provincetown-tuned forecast. No I/O here."""

from __future__ import annotations

from bisect import bisect_left, bisect_right
from datetime import datetime, timedelta
from typing import NamedTuple, Sequence

# NWPS lists NAVD88 at -5.462 ft for gauge PVHM3, so ft MLLW = ft NAVD88 + 5.462.
# https://api.water.noaa.gov/nwps/v1/gauges/pvhm3 (policy/usgs-macmillan.md, section 6)
NAVD88_TO_MLLW_FT = 5.462

PEAK_WINDOW = timedelta(hours=2)
MIN_GAUGE_SAMPLES = 14
MAX_GAUGE_GAP = timedelta(minutes=33)
MIN_LEAD = timedelta(hours=1)
# A high is settled once the gauge has reported past the end of its window.
SETTLE = PEAK_WINDOW

# Tuned forecast, method recent-miss-1. Subtract part of the mean miss at the last four highs.
# The weights were fitted on 2017-2023 runs, then checked on 2024-2026 runs.
TUNED_METHOD = "recent-miss-1"
RECENT_HIGHS = 4
MIN_RECENT_HIGHS = 3
RECENT_LEAD = timedelta(hours=24)
RECENT_AGE = timedelta(days=14)
WEIGHTS = ((12.0, 0.6), (36.0, 0.4), (60.0, 0.3))  # (hours ahead, share of the miss removed)

Point = tuple[datetime, float]


class Peak(NamedTuple):
    at: datetime
    ft: float


class Miss(NamedTuple):
    """The miss (forecast minus observed) of one run at one settled high."""

    high_at: datetime
    issued_at: datetime
    ft: float


def forecast_high(points: Sequence[Point], high_at: datetime) -> float | None:
    """Peak of an hourly forecast near a high tide, with a parabola through the top three hours."""
    times = [p[0] for p in points]
    near = points[bisect_left(times, high_at - PEAK_WINDOW) : bisect_right(times, high_at + PEAK_WINDOW)]
    if len(near) < 4 or near[-1][0] < high_at + timedelta(hours=1) or near[0][0] > high_at - timedelta(hours=1):
        return None
    top = max(range(len(near)), key=lambda i: near[i][1])
    value = near[top][1]
    if 0 < top < len(near) - 1:
        before, after = near[top - 1], near[top + 1]
        if after[0] - near[top][0] == near[top][0] - before[0]:
            curve = before[1] - 2 * value + after[1]
            if curve < 0:
                value -= (before[1] - after[1]) ** 2 / (8 * curve)
    return value


def observed_high(readings_navd88: Sequence[Point], high_at: datetime) -> Peak | None:
    """Highest gauge reading near a high tide in ft MLLW, or None when the gauge has a gap there."""
    start, end = high_at - PEAK_WINDOW, high_at + PEAK_WINDOW
    times = [p[0] for p in readings_navd88]
    near = readings_navd88[bisect_left(times, start) : bisect_right(times, end)]
    if len(near) < MIN_GAUGE_SAMPLES:
        return None
    edges = [start, *(p[0] for p in near), end]
    if any(b - a > MAX_GAUGE_GAP for a, b in zip(edges, edges[1:])):
        return None
    at, ft = max(near, key=lambda p: p[1])
    return Peak(at, ft + NAVD88_TO_MLLW_FT)


def recent_miss(misses: Sequence[Miss], issued_at: datetime) -> float | None:
    """Mean miss at the last few highs that were settled when a run came out.

    Each high counts once, through the newest run issued before it.
    """
    newest: dict[datetime, Miss] = {}
    for m in misses:
        settled = m.high_at + SETTLE <= issued_at and m.high_at > issued_at - RECENT_AGE
        if settled and m.high_at - m.issued_at <= RECENT_LEAD:
            held = newest.get(m.high_at)
            if held is None or m.issued_at > held.issued_at:
                newest[m.high_at] = m
    last = [newest[t].ft for t in sorted(newest)[-RECENT_HIGHS:]]
    return sum(last) / len(last) if len(last) >= MIN_RECENT_HIGHS else None


def tuned(value_ft: float, valid_at: datetime, issued_at: datetime, miss_ft: float | None) -> float | None:
    if miss_ft is None:
        return None
    lead = (valid_at - issued_at).total_seconds() / 3600
    weight = WEIGHTS[0][1] if lead <= WEIGHTS[0][0] else WEIGHTS[-1][1]
    for (h0, w0), (h1, w1) in zip(WEIGHTS, WEIGHTS[1:]):
        if h0 < lead <= h1:
            weight = w0 + (w1 - w0) * (lead - h0) / (h1 - h0)
    return value_ft - weight * miss_ft
