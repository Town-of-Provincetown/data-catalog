"""Read-only routes under /v1/environment/water-forecast. No upstream calls."""

from __future__ import annotations

import time
from datetime import datetime, timedelta, timezone
from typing import Any, Callable

from observations.contract import format_utc, parse_utc

from .model import NAVD88_TO_MLLW_FT, TUNED_METHOD, tuned
from .store import ForecastRunStore

PREFIX = "/v1/environment/water-forecast"
MAX_RANGE = timedelta(days=31)
ACCURACY_CACHE_SECONDS = 600
# The tuning weights were fitted on earlier runs, so accuracy starts after them.
ACCURACY_SINCE = datetime(2024, 1, 1, tzinfo=timezone.utc)
LEAD_GROUPS = ((1, 24), (24, 48), (48, 72))
HIGH_WATER_FT = 11.5  # NWS action stage
BIGGEST = 30
ATTRIBUTION = (
    "Forecasts: NOAA National Water Prediction Service, with archived runs from the Iowa Environmental Mesonet. "
    "Observed: U.S. Geological Survey station USGS-420259070105600, converted to MLLW by the Town of Provincetown. "
    "Tides: NOAA CO-OPS."
)


class BadRequest(ValueError):
    """The message is safe to show to the caller."""


def _feet(value: float | None) -> float | None:
    return None if value is None else round(value, 2)


def _stamp(value: datetime | None) -> str | None:
    return format_utc(value) if value else None


def _header() -> dict[str, Any]:
    return {
        "version": 1, "gauge": "PVHM3", "units": "ft", "datum": "MLLW",
        "navd88_to_mllw_ft": NAVD88_TO_MLLW_FT, "tuned_method": TUNED_METHOD, "attribution": ATTRIBUTION,
    }


class WaterForecastAPI:
    def __init__(self, store: ForecastRunStore, *, clock: Callable[[], float] = time.monotonic) -> None:
        self.store = store
        self.clock = clock
        self._accuracy: tuple[float, dict[str, Any]] | None = None

    def get(self, route: str, param: Callable[[str], str | None]) -> tuple[dict[str, Any], int] | None:
        """Return (payload, cache seconds), or None for an unknown route."""
        if route == "/runs":
            return self._runs(*self._range(param)), 60
        if route == "/highs":
            return self._highs(*self._range(param)), 60
        if route == "/accuracy":
            return self._cached_accuracy(), ACCURACY_CACHE_SECONDS
        return None

    @staticmethod
    def _range(param: Callable[[str], str | None]) -> tuple[datetime, datetime]:
        try:
            start, end = parse_utc(param("start") or ""), parse_utc(param("end") or "")
        except ValueError as exc:
            raise BadRequest("start and end must be UTC timestamps that end in Z") from exc
        if end < start:
            raise BadRequest("end must not be before start")
        if end - start > MAX_RANGE:
            raise BadRequest(f"The range must not be longer than {MAX_RANGE.days} days")
        return start, end

    def _runs(self, start: datetime, end: datetime) -> dict[str, Any]:
        runs = []
        for run in self.store.runs(start, end):
            points = [
                [format_utc(at), ft, _feet(tuned(ft, at, run.issued_at, run.recent_miss_ft))] for at, ft in run.points
            ]
            runs.append({
                "issued_at": format_utc(run.issued_at), "source": run.source,
                "recent_miss_ft": _feet(run.recent_miss_ft), "tuned_live": run.recent_miss_live, "points": points,
            })
        return {**_header(), "point_fields": ["valid_at", "forecast_ft", "tuned_ft"], "runs": runs}

    def _highs(self, start: datetime, end: datetime) -> dict[str, Any]:
        highs = []
        for high in self.store.highs(start, end):
            observed = high["observed_ft"]
            runs = []
            for run in high["runs"]:
                adjusted = tuned(run["forecast_ft"], high["high_at"], run["issued_at"], run["recent_miss_ft"])
                runs.append({
                    "issued_at": format_utc(run["issued_at"]),
                    "hours_ahead": round((high["high_at"] - run["issued_at"]).total_seconds() / 3600, 1),
                    "forecast_ft": _feet(run["forecast_ft"]),
                    "miss_ft": None if observed is None else _feet(run["forecast_ft"] - observed),
                    "tuned_ft": _feet(adjusted),
                    "tuned_miss_ft": None if observed is None or adjusted is None else _feet(adjusted - observed),
                    "tuned_live": run["live"],
                })
            highs.append({
                "high_at": format_utc(high["high_at"]), "tide_ft": _feet(high["tide_ft"]),
                "observed_ft": _feet(observed), "observed_at": _stamp(high["observed_at"]),
                "provisional": high["provisional"], "runs": runs,
            })
        return {**_header(), "highs": highs}

    def _cached_accuracy(self) -> dict[str, Any]:
        now = self.clock()
        if self._accuracy is None or now - self._accuracy[0] >= ACCURACY_CACHE_SECONDS:
            self._accuracy = (now, self._build_accuracy())
        return self._accuracy[1]

    def _build_accuracy(self) -> dict[str, Any]:
        rows = []
        for high in self.store.highs(ACCURACY_SINCE, datetime.now(timezone.utc)):
            if high["observed_ft"] is None:
                continue
            for run in high["runs"]:
                adjusted = tuned(run["forecast_ft"], high["high_at"], run["issued_at"], run["recent_miss_ft"])
                if adjusted is not None:
                    lead = (high["high_at"] - run["issued_at"]).total_seconds() / 3600
                    rows.append((lead, high["high_at"], run["forecast_ft"], adjusted, high["tide_ft"], high["observed_ft"]))
        groups = []
        for scope, floor in (("all", None), ("forecast_action_stage", HIGH_WATER_FT)):
            for low, top in LEAD_GROUPS:
                # Group by what was forecast, not by what happened. Picking tides by their outcome
                # would make every forecast look too low.
                kept = [r for r in rows if low <= r[0] < top and (floor is None or r[2] >= floor)]
                if kept:
                    n = len(kept)
                    groups.append({
                        "scope": scope, "hours_from": low, "hours_to": top, "forecasts": n, "highs": len({r[1] for r in kept}),
                        "forecast_mean_miss_ft": _feet(sum(abs(r[2] - r[5]) for r in kept) / n),
                        "forecast_bias_ft": _feet(sum(r[2] - r[5] for r in kept) / n),
                        "tuned_mean_miss_ft": _feet(sum(abs(r[3] - r[5]) for r in kept) / n),
                        "tide_table_mean_miss_ft": _feet(sum(abs(r[4] - r[5]) for r in kept) / n),
                    })
        summary = self.store.summary()
        return {
            **_header(), "since": format_utc(ACCURACY_SINCE), "groups": groups,
            "biggest_highs": [{"high_at": format_utc(at), "observed_ft": _feet(ft)} for at, ft in self.store.biggest_highs(BIGGEST)],
            "stored": {
                "runs": summary["runs"], "first_issued_at": _stamp(summary["first_issued_at"]),
                "last_issued_at": _stamp(summary["last_issued_at"]),
            },
        }
