"""In-memory transactional observation & revision store matching PostgresObservationStore (#143)."""

from __future__ import annotations

import copy
import hashlib
import json
import threading
from datetime import datetime, timedelta, timezone
from typing import Any

from observations.contract import (
    check_freshness,
    decode_cursor,
    encode_cursor,
    format_utc,
    observation_identity_key,
    parse_utc,
    validate_health_event,
    validate_observation,
    validate_summary,
)

RESTRICTED_FIELDS = frozenset({"station_id", "did", "lsid", "tx_id"})
STAFF_ONLY_FIELDS = frozenset({"battery_status", "rx_state"})


def compute_content_hash(row: dict[str, Any]) -> str:
    """Stable SHA-256 content identity excluding retrieved_at / retry timestamps."""
    payload = {
        "values": row.get("values") or {},
        "units": row.get("units") or {},
        "quality": row.get("quality"),
        "approval_status": row.get("approval_status"),
        "qualifier": row.get("qualifier"),
        "withdrawn": bool(row.get("withdrawn", False)),
        "vertical_reference": row.get("vertical_reference"),
        "mapping_version": row.get("mapping_version"),
        "window_start_at": row.get("window_start_at"),
        "window_end_at": row.get("window_end_at"),
        "permitted_fields": sorted(row.get("permitted_fields") or []),
    }
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def enforce_source_access(row: dict[str, Any], *, access_tier: str = "public") -> None:
    vals = row.get("values") or {}
    if any(k in RESTRICTED_FIELDS for k in vals):
        bad = sorted(set(vals.keys()) & RESTRICTED_FIELDS)
        raise ValueError(f"Restricted identifier fields rejected from observation store: {bad}")
    if access_tier == "public" and any(k in STAFF_ONLY_FIELDS for k in vals):
        bad = sorted(set(vals.keys()) & STAFF_ONLY_FIELDS)
        raise ValueError(f"Staff-only diagnostic fields rejected from public observation store: {bad}")


class MemoryObservationArchiveStore:
    """Thread-safe, transactional in-memory reference matching PostgresObservationStore."""

    def __init__(self, *, mode: str = "live") -> None:
        if mode not in ("live", "test"):
            raise ValueError(f"Invalid mode: {mode!r}")
        self.mode = mode
        self._lock = threading.RLock()
        self._series: dict[tuple[str, str, str], dict[str, Any]] = {}
        self._accepted: dict[tuple[str, str, str, str, str, int], dict[str, Any]] = {}
        self._revisions: dict[tuple[str, str, str, str, str, int], list[dict[str, Any]]] = {}
        self._checkpoints: dict[str, dict[str, Any]] = {}
        self._locks: dict[str, tuple[str, datetime]] = {}
        self._invalidations: list[dict[str, Any]] = []
        self._health_events: list[dict[str, Any]] = []
        self._summaries: dict[tuple[str, str, str, str, str, str], dict[str, Any]] = {}
        self._inv_seq = 0

    def ensure_series(
        self,
        *,
        station: str,
        sensor: str,
        source: str,
        dataset: str,
        edition: str,
        provider_series_id: str | None = None,
        access_tier: str = "public",
        retention_policy: str = "indefinite",
        synthetic: bool = False,
        vertical_reference: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        if self.mode == "live" and (synthetic or source == "synthetic"):
            raise ValueError("Synthetic series rejected in live storage mode")
        with self._lock:
            skey = (station, sensor, source)
            rec = self._series.get(skey)
            if rec is None:
                rec = {
                    "series_id": len(self._series) + 1,
                    "station": station,
                    "sensor": sensor,
                    "source": source,
                    "provider_series_id": provider_series_id,
                    "dataset": dataset,
                    "edition": edition,
                    "access_tier": access_tier,
                    "retention_policy": retention_policy,
                    "synthetic": synthetic,
                    "vertical_reference": copy.deepcopy(vertical_reference),
                }
                self._series[skey] = rec
            else:
                rec["dataset"] = dataset
                rec["edition"] = edition
                if provider_series_id is not None:
                    rec["provider_series_id"] = provider_series_id
            return copy.deepcopy(rec)

    def put_batch(
        self,
        rows: list[dict[str, Any]],
        *,
        expected_units: dict[str, str] | None = None,
        access_tier: str = "public",
    ) -> dict[str, Any]:
        # Validate every row BEFORE mutating state so failed batches roll back cleanly
        prepared: list[tuple[tuple[str, str, str, str, str, int], dict[str, Any], str]] = []
        for raw in rows:
            row = copy.deepcopy(raw)
            validate_observation(row, allow_synthetic=(self.mode == "test"), expected_units=expected_units)
            enforce_source_access(row, access_tier=access_tier)
            if row.get("quality") == "withdrawn":
                row["withdrawn"] = True
            key = observation_identity_key(row)
            chash = compute_content_hash(row)
            prepared.append((key, row, chash))

        with self._lock:
            inserted = 0
            revised = 0
            unchanged = 0
            ranges: dict[str, list[datetime]] = {}
            invalidation_spans: dict[tuple[str, str, str], list[datetime]] = {}

            for key, row, chash in prepared:
                self.ensure_series(
                    station=row["station"],
                    sensor=row["sensor"],
                    source=row["source"],
                    dataset=row.get("dataset") or f"{row['source']}.{row['station']}",
                    edition=row.get("edition") or "2026-12-15.1",
                    provider_series_id=row.get("series"),
                    access_tier=access_tier,
                    synthetic=bool(row.get("synthetic", False)),
                    vertical_reference=row.get("vertical_reference"),
                )
                existing = self._accepted.get(key)
                rev_dt = parse_utc(row.get("provider_revised_at") or row["observed_at"])
                obs_dt = parse_utc(row["observed_at"])

                if existing is None:
                    row["first_retrieved_at"] = row.get("first_retrieved_at") or row["retrieved_at"]
                    row["revision_num"] = 1
                    row["content_hash"] = chash
                    self._accepted[key] = row
                    self._revisions[key] = [copy.deepcopy(row)]
                    inserted += 1
                    reason = "withdrawal" if row.get("withdrawn") else "insert"
                else:
                    ex_rev_dt = parse_utc(existing.get("provider_revised_at") or existing["observed_at"])
                    if chash == existing["content_hash"] or rev_dt < ex_rev_dt:
                        unchanged += 1
                        continue
                    row["first_retrieved_at"] = existing.get("first_retrieved_at") or existing["retrieved_at"]
                    hist = self._revisions.setdefault(key, [copy.deepcopy(existing)])
                    row["revision_num"] = len(hist) + 1
                    row["content_hash"] = chash
                    hist.append(copy.deepcopy(row))
                    self._accepted[key] = row
                    revised += 1
                    reason = "withdrawal" if row.get("withdrawn") else "revision"

                b = ranges.setdefault(row["station"], [obs_dt, obs_dt])
                b[0] = min(b[0], obs_dt)
                b[1] = max(b[1], obs_dt)
                inv_b = invalidation_spans.setdefault((row["station"], row["source"], reason), [obs_dt, obs_dt])
                inv_b[0] = min(inv_b[0], obs_dt)
                inv_b[1] = max(inv_b[1], obs_dt)

            for (st, src, reason), (mn, mx) in sorted(invalidation_spans.items()):
                self._inv_seq += 1
                self._invalidations.append(
                    {
                        "invalidation_id": self._inv_seq,
                        "station": st,
                        "source": src,
                        "min_observed_at": format_utc(mn, preserve_millis=True),
                        "max_observed_at": format_utc(mx, preserve_millis=True),
                        "reason": reason,
                        "status": "pending",
                    }
                )

            affected_ranges = [
                {
                    "station": st,
                    "min_observed_at": format_utc(b[0], preserve_millis=True),
                    "max_observed_at": format_utc(b[1], preserve_millis=True),
                }
                for st, b in sorted(ranges.items())
            ]
            return {
                "inserted": inserted,
                "revised": revised,
                "unchanged": unchanged,
                "affected_ranges": affected_ranges,
            }

    def latest(
        self,
        station: str,
        kind: str = "current",
        *,
        now: datetime | None = None,
        max_age_seconds: int | None = None,
        sensor: str | None = None,
    ) -> dict[str, dict[str, Any]]:
        now_dt = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
        with self._lock:
            by_sensor: dict[str, dict[str, Any]] = {}
            for row in self._accepted.values():
                if row["station"] != station or row["kind"] != kind or row.get("withdrawn"):
                    continue
                if sensor is not None and row["sensor"] != sensor:
                    continue
                prev = by_sensor.get(row["sensor"])
                if prev is None or parse_utc(row["observed_at"]) > parse_utc(prev["observed_at"]):
                    by_sensor[row["sensor"]] = row

            out: dict[str, dict[str, Any]] = {}
            for s_name, row in sorted(by_sensor.items()):
                out[s_name] = {
                    "observation": copy.deepcopy(row),
                    "freshness": check_freshness(
                        row["observed_at"],
                        now=now_dt,
                        expires_at=row.get("expires_at"),
                        max_age_seconds=max_age_seconds,
                    ),
                    "revisions": len(self._revisions.get(observation_identity_key(row), [])),
                }
            return out

    def range(
        self,
        *,
        station: str,
        start: str,
        end: str,
        kind: str | None = None,
        sensor: str | None = None,
        cursor: str | None = None,
        limit: int = 500,
        include_withdrawn: bool = False,
        expected_step_seconds: int | None = None,
    ) -> dict[str, Any]:
        if limit < 1 or limit > 5000:
            raise ValueError("limit must be between 1 and 5000")
        start_dt = parse_utc(start)
        end_dt = parse_utc(end)
        if end_dt < start_dt:
            raise ValueError("end must be >= start")
        cursor_tuple = decode_cursor(cursor) if cursor else None

        with self._lock:
            matching = []
            for row in self._accepted.values():
                if row["station"] != station:
                    continue
                if kind is not None and row["kind"] != kind:
                    continue
                if sensor is not None and row["sensor"] != sensor:
                    continue
                if not include_withdrawn and row.get("withdrawn"):
                    continue
                obs_dt = parse_utc(row["observed_at"])
                if not (start_dt < obs_dt <= end_dt):
                    continue
                matching.append(row)

            def sort_key(r: dict[str, Any]) -> tuple[str, str, str, int]:
                return (
                    format_utc(parse_utc(r["observed_at"]), preserve_millis=True),
                    r["sensor"],
                    r["kind"],
                    int(r["interval_s"]),
                )

            matching.sort(key=sort_key)
            filtered = [r for r in matching if sort_key(r) > cursor_tuple] if cursor_tuple else matching
            page = [copy.deepcopy(r) for r in filtered[:limit]]
            next_cursor = (
                encode_cursor(
                    page[-1]["observed_at"],
                    page[-1]["sensor"],
                    page[-1]["kind"],
                    int(page[-1]["interval_s"]),
                )
                if len(filtered) > limit
                else None
            )
            distinct_times = sorted({parse_utc(r["observed_at"]) for r in matching if not r.get("withdrawn")})
            return {
                "rows": page,
                "next_cursor": next_cursor,
                "coverage": _build_coverage(start_dt, end_dt, distinct_times, expected_step_seconds),
            }

    def revisions_for(self, row: dict[str, Any]) -> list[dict[str, Any]]:
        with self._lock:
            return copy.deepcopy(self._revisions.get(observation_identity_key(row), []))

    def get_checkpoint(self, job_key: str) -> dict[str, Any] | None:
        with self._lock:
            cp = self._checkpoints.get(job_key)
            return copy.deepcopy(cp) if cp is not None else None

    def set_checkpoint(self, job_key: str, payload: dict[str, Any]) -> None:
        with self._lock:
            self._checkpoints[job_key] = copy.deepcopy(payload)

    def acquire_lock(
        self,
        lock_key: str,
        owner_id: str,
        *,
        ttl_seconds: int = 300,
        now: datetime | None = None,
    ) -> bool:
        cur = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
        with self._lock:
            existing = self._locks.get(lock_key)
            if existing is None or existing[1] <= cur or existing[0] == owner_id:
                self._locks[lock_key] = (owner_id, cur + timedelta(seconds=ttl_seconds))
                return True
            return False

    def release_lock(self, lock_key: str, owner_id: str) -> bool:
        with self._lock:
            existing = self._locks.get(lock_key)
            if existing and existing[0] == owner_id:
                del self._locks[lock_key]
                return True
            return False

    def pending_invalidations(
        self, *, station: str | None = None, source: str | None = None
    ) -> list[dict[str, Any]]:
        with self._lock:
            return [
                copy.deepcopy(inv)
                for inv in self._invalidations
                if inv["status"] == "pending"
                and (station is None or inv["station"] == station)
                and (source is None or inv["source"] == source)
            ]

    def mark_invalidated(self, invalidation_ids: list[int]) -> int:
        id_set = set(invalidation_ids)
        count = 0
        with self._lock:
            for inv in self._invalidations:
                if inv["invalidation_id"] in id_set and inv["status"] == "pending":
                    inv["status"] = "processed"
                    count += 1
        return count

    def put_summary(self, summary: dict[str, Any]) -> None:
        validate_summary(summary, allow_synthetic=(self.mode == "test"))
        with self._lock:
            key = (
                summary["station"],
                summary["source"],
                summary["period_kind"],
                summary["period_label_eastern"],
                summary["parent_edition"],
                summary["calculation_version"],
            )
            self._summaries[key] = copy.deepcopy(summary)

    def list_summaries(
        self,
        station: str,
        *,
        period_kind: str | None = None,
        period_label_eastern: str | None = None,
    ) -> list[dict[str, Any]]:
        with self._lock:
            out = [
                copy.deepcopy(s)
                for s in self._summaries.values()
                if s["station"] == station
                and (period_kind is None or s["period_kind"] == period_kind)
                and (period_label_eastern is None or s["period_label_eastern"] == period_label_eastern)
            ]
            out.sort(key=lambda s: (s["window_start_utc"], s["period_kind"], s["period_label_eastern"]))
            return out

    def record_health_event(self, event: dict[str, Any]) -> None:
        validate_health_event(event)
        if self.mode == "live" and event.get("synthetic"):
            raise ValueError("Synthetic health event rejected in live mode")
        with self._lock:
            self._health_events.append(copy.deepcopy(event))

    def latest_health_events(self, *, station: str | None = None) -> dict[str, dict[str, Any]]:
        with self._lock:
            latest: dict[str, dict[str, Any]] = {}
            for ev in self._health_events:
                if station is not None and ev["station"] != station:
                    continue
                latest[ev["feed_id"]] = copy.deepcopy(ev)
            return latest

    def stats(self) -> dict[str, int]:
        with self._lock:
            total_rev = sum(len(v) for v in self._revisions.values())
            withdrawn_count = sum(1 for r in self._accepted.values() if r.get("withdrawn"))
            return {
                "series": len(self._series),
                "accepted_rows": len(self._accepted),
                "withdrawn_rows": withdrawn_count,
                "total_revisions": total_rev,
                "checkpoints": len(self._checkpoints),
                "pending_invalidations": len(self.pending_invalidations()),
                "summaries": len(self._summaries),
                "health_events": len(self._health_events),
            }


def _build_coverage(
    start_dt: datetime,
    end_dt: datetime,
    distinct_times: list[datetime],
    expected_step_seconds: int | None,
) -> dict[str, Any]:
    gaps: list[dict[str, Any]] = []
    expected_count: int | None = None
    completeness_ratio: float | None = None
    observed_count = len(distinct_times)
    if expected_step_seconds and expected_step_seconds > 0:
        total_s = int((end_dt - start_dt).total_seconds())
        expected_count = max(0, total_s // expected_step_seconds)
        completeness_ratio = (
            round(min(1.0, observed_count / expected_count), 4)
            if expected_count > 0
            else (1.0 if observed_count > 0 else 0.0)
        )
        for prev_t, cur_t in zip(distinct_times, distinct_times[1:]):
            diff_s = int((cur_t - prev_t).total_seconds())
            if diff_s > expected_step_seconds:
                missing = (diff_s // expected_step_seconds) - 1
                if missing >= 1:
                    gaps.append(
                        {
                            "start": format_utc(prev_t),
                            "end": format_utc(cur_t),
                            "missing_intervals": missing,
                            "reason": "missing_upstream_intervals",
                        }
                    )
    return {
        "expected_count": expected_count,
        "observed_count": observed_count,
        "completeness_ratio": completeness_ratio,
        "earliest_at": format_utc(distinct_times[0]) if distinct_times else None,
        "latest_at": format_utc(distinct_times[-1]) if distinct_times else None,
        "gaps": gaps,
    }
