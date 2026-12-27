"""PostgreSQL storage for forecast runs, observed highs and scores (migration 003)."""

from __future__ import annotations

import hashlib
import json
from datetime import datetime, timedelta, timezone
from typing import Any, Iterable, NamedTuple, Sequence

from observations.contract import format_utc, parse_utc

from .model import Miss, Peak, Point


class Run(NamedTuple):
    issued_at: datetime
    content_hash: str
    points: list[Point]
    source: str
    recent_miss_ft: float | None
    recent_miss_live: bool


def _utc(value: datetime | None) -> datetime | None:
    return value.astimezone(timezone.utc) if value else None


def _pack(points: Sequence[Point]) -> str:
    return json.dumps([[format_utc(at), ft] for at, ft in points], separators=(",", ":"))


def _run(row: tuple[Any, ...]) -> Run:
    points = [(parse_utc(at), float(ft)) for at, ft in row[2]]
    return Run(_utc(row[0]), row[1], points, row[3], row[4], row[5])


RUN_COLUMNS = "r.issued_at, r.content_hash, r.points, r.source, r.recent_miss_ft, r.recent_miss_live"
# The first and last valid time of a run. Points are stored in time order.
RUN_START = "(r.points->0->>0)::timestamptz"
RUN_END = "(r.points->-1->>0)::timestamptz"
LONGEST_RUN = timedelta(days=10)


class ForecastRunStore:
    def __init__(self, dsn: str) -> None:
        self.dsn = dsn

    def _connect(self):
        import psycopg

        return psycopg.connect(self.dsn)

    # Writes, used by the worker only.

    def add_runs(self, runs: dict[datetime, list[Point]], *, source: str, retrieved_at: datetime) -> int:
        """Store runs not held yet. A corrected NWPS run with the same issue time is kept beside the first."""
        added = 0
        with self._connect() as conn, conn.cursor() as cur:
            for issued_at, points in runs.items():
                packed = _pack(points)
                digest = hashlib.sha256(packed.encode()).hexdigest()
                # The archive only fills gaps. It never adds a second copy of a run NWPS already gave us.
                gap_only = "WHERE NOT EXISTS (SELECT 1 FROM water_forecast_runs WHERE issued_at = %(issued)s)" if source == "iem" else ""
                cur.execute(
                    f"""INSERT INTO water_forecast_runs (issued_at, content_hash, points, source, first_retrieved_at)
                        SELECT %(issued)s, %(hash)s, %(points)s::jsonb, %(source)s, %(now)s {gap_only}
                        ON CONFLICT DO NOTHING""",
                    {"issued": issued_at, "hash": digest, "points": packed, "source": source, "now": retrieved_at},
                )
                added += cur.rowcount
        return added

    def save_highs(self, highs: Iterable[tuple[datetime, float, Peak | None, bool]], *, checked_at: datetime) -> None:
        rows = [
            (at, tide, peak.ft if peak else None, peak.at if peak else None, provisional, checked_at)
            for at, tide, peak, provisional in highs
        ]
        with self._connect() as conn, conn.cursor() as cur:
            cur.executemany(
                """INSERT INTO water_forecast_highs (high_at, tide_ft, observed_ft, observed_at, provisional, checked_at)
                   VALUES (%s, %s, %s, %s, %s, %s)
                   ON CONFLICT (high_at) DO UPDATE SET
                     tide_ft = EXCLUDED.tide_ft,
                     observed_ft = COALESCE(EXCLUDED.observed_ft, water_forecast_highs.observed_ft),
                     observed_at = COALESCE(EXCLUDED.observed_at, water_forecast_highs.observed_at),
                     provisional = CASE WHEN EXCLUDED.observed_ft IS NULL
                       THEN water_forecast_highs.provisional ELSE EXCLUDED.provisional END,
                     checked_at = EXCLUDED.checked_at""",
                rows,
            )

    def save_scores(self, scores: Iterable[tuple[datetime, datetime, str, float]]) -> None:
        with self._connect() as conn, conn.cursor() as cur:
            cur.executemany(
                """INSERT INTO water_forecast_scores (high_at, issued_at, content_hash, forecast_ft)
                   VALUES (%s, %s, %s, %s) ON CONFLICT DO NOTHING""",
                list(scores),
            )

    def set_recent_misses(self, rows: Iterable[tuple[float, bool, datetime, str]]) -> None:
        """Set the recent miss once. It is never changed later, so it stays what the page showed."""
        with self._connect() as conn, conn.cursor() as cur:
            cur.executemany(
                """UPDATE water_forecast_runs SET recent_miss_ft = %s, recent_miss_live = %s
                   WHERE issued_at = %s AND content_hash = %s AND recent_miss_ft IS NULL""",
                list(rows),
            )

    # Reads, shared by the worker and the API.

    def runs(self, start: datetime, end: datetime) -> list[Run]:
        """Runs with at least one point from start to end, oldest first."""
        with self._connect() as conn:
            rows = conn.execute(
                f"""SELECT {RUN_COLUMNS} FROM water_forecast_runs r
                    WHERE r.issued_at BETWEEN %s AND %s AND {RUN_START} <= %s AND {RUN_END} >= %s
                    ORDER BY r.issued_at, r.first_retrieved_at""",
                (start - LONGEST_RUN, end + timedelta(days=1), end, start),
            ).fetchall()
        return [_run(row) for row in rows]

    def runs_without_recent_miss(self, start: datetime) -> list[tuple[datetime, str, str]]:
        with self._connect() as conn:
            rows = conn.execute(
                """SELECT issued_at, content_hash, source FROM water_forecast_runs
                   WHERE recent_miss_ft IS NULL AND issued_at >= %s ORDER BY issued_at""",
                (start,),
            ).fetchall()
        return [(_utc(at), digest, source) for at, digest, source in rows]

    def misses(self, start: datetime) -> list[Miss]:
        with self._connect() as conn:
            rows = conn.execute(
                """SELECT s.high_at, s.issued_at, s.forecast_ft - h.observed_ft
                   FROM water_forecast_scores s JOIN water_forecast_highs h USING (high_at)
                   WHERE h.observed_ft IS NOT NULL AND s.high_at >= %s ORDER BY s.high_at, s.issued_at""",
                (start,),
            ).fetchall()
        return [Miss(_utc(high), _utc(issued), ft) for high, issued, ft in rows]

    def newest_observed_high(self) -> datetime | None:
        with self._connect() as conn:
            return _utc(conn.execute("SELECT MAX(high_at) FROM water_forecast_highs WHERE observed_ft IS NOT NULL").fetchone()[0])

    def highs(self, start: datetime, end: datetime) -> list[dict[str, Any]]:
        """Highs from start to end with every scored run."""
        with self._connect() as conn:
            rows = conn.execute(
                """SELECT h.high_at, h.tide_ft, h.observed_ft, h.observed_at, h.provisional,
                          s.issued_at, s.forecast_ft, r.recent_miss_ft, r.recent_miss_live
                   FROM water_forecast_highs h
                   LEFT JOIN water_forecast_scores s USING (high_at)
                   LEFT JOIN water_forecast_runs r USING (issued_at, content_hash)
                   WHERE h.high_at BETWEEN %s AND %s
                   ORDER BY h.high_at, s.issued_at, r.first_retrieved_at""",
                (start, end),
            ).fetchall()
        out: dict[datetime, dict[str, Any]] = {}
        for high, tide, observed, observed_at, provisional, issued, forecast, miss, live in rows:
            entry = out.setdefault(high, {
                "high_at": _utc(high), "tide_ft": tide, "observed_ft": observed,
                "observed_at": _utc(observed_at), "provisional": provisional, "runs": [],
            })
            if issued is not None:
                entry["runs"].append({"issued_at": _utc(issued), "forecast_ft": forecast, "recent_miss_ft": miss, "live": live})
        return list(out.values())

    def biggest_highs(self, limit: int) -> list[tuple[datetime, float]]:
        """The highest observed tides that have at least one scored run."""
        with self._connect() as conn:
            rows = conn.execute(
                """SELECT h.high_at, h.observed_ft FROM water_forecast_highs h
                   WHERE h.observed_ft IS NOT NULL AND EXISTS (SELECT 1 FROM water_forecast_scores s WHERE s.high_at = h.high_at)
                   ORDER BY h.observed_ft DESC LIMIT %s""",
                (limit,),
            ).fetchall()
        return [(_utc(at), ft) for at, ft in rows]

    def summary(self) -> dict[str, Any]:
        with self._connect() as conn:
            first, last, count = conn.execute("SELECT MIN(issued_at), MAX(issued_at), COUNT(*) FROM water_forecast_runs").fetchone()
        return {"first_issued_at": _utc(first), "last_issued_at": _utc(last), "runs": count}
