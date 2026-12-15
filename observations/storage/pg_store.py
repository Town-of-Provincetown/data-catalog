"""PostgreSQL 16 storage backend implementing transactional idempotent observations & revisions (#143)."""

from __future__ import annotations

import json
from datetime import datetime, timezone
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

from .memory_store import _build_coverage, compute_content_hash, enforce_source_access


def _parse_db_ts(val: Any) -> datetime:
    if isinstance(val, datetime):
        return val.astimezone(timezone.utc) if val.tzinfo else val.replace(tzinfo=timezone.utc)
    return parse_utc(str(val))


def _fmt_db_iso(val: Any, *, preserve_millis: bool = False) -> str | None:
    if val is None:
        return None
    return format_utc(_parse_db_ts(val), preserve_millis=preserve_millis)


def _row_to_observation(rec: tuple[Any, ...]) -> dict[str, Any]:
    (
        station,
        sensor,
        source,
        series,
        dataset,
        edition,
        synthetic,
        kind,
        observed_at,
        interval_s,
        window_start_at,
        window_end_at,
        revision_num,
        provider_revised_at,
        first_retrieved_at,
        last_retrieved_at,
        expires_at,
        values_json,
        units_json,
        quality,
        approval_status,
        qualifier,
        permitted_fields,
        mapping_version,
        attribution,
        vertical_reference_json,
        is_withdrawn,
    ) = rec
    obs: dict[str, Any] = {
        "version": 1,
        "dataset": dataset,
        "edition": edition,
        "station": station,
        "sensor": sensor,
        "source": source,
        "series": series,
        "kind": kind,
        "observed_at": _fmt_db_iso(observed_at, preserve_millis=True),
        "window_start_at": _fmt_db_iso(window_start_at),
        "window_end_at": _fmt_db_iso(window_end_at),
        "interval_s": int(interval_s),
        "retrieved_at": _fmt_db_iso(last_retrieved_at),
        "first_retrieved_at": _fmt_db_iso(first_retrieved_at),
        "provider_revised_at": _fmt_db_iso(provider_revised_at),
        "expires_at": _fmt_db_iso(expires_at),
        "values": values_json if isinstance(values_json, dict) else json.loads(values_json),
        "units": units_json if isinstance(units_json, dict) else json.loads(units_json),
        "vertical_reference": (
            vertical_reference_json
            if vertical_reference_json is None or isinstance(vertical_reference_json, dict)
            else json.loads(vertical_reference_json)
        ),
        "quality": quality,
        "approval_status": approval_status,
        "qualifier": qualifier,
        "permitted_fields": (
            permitted_fields if isinstance(permitted_fields, list) else json.loads(permitted_fields)
        ),
        "attribution": attribution,
        "mapping_version": mapping_version,
        "revision_id": int(revision_num),
        "withdrawn": bool(is_withdrawn),
        "synthetic": bool(synthetic),
    }
    return obs


class PostgresObservationStore:
    """Thread-safe PostgreSQL 16 observation store using psycopg and advisory xact locks."""

    def __init__(self, dsn: str, *, mode: str = "live") -> None:
        if mode not in ("live", "test"):
            raise ValueError(f"Invalid mode: {mode!r}")
        if not dsn or not isinstance(dsn, str):
            raise ValueError("PostgresObservationStore requires a PostgreSQL DSN")
        self.dsn = dsn
        self.mode = mode

    def _connect(self):
        import psycopg

        return psycopg.connect(self.dsn)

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
    ) -> int:
        if self.mode == "live" and (synthetic or source == "synthetic"):
            raise ValueError("Synthetic series rejected in live storage mode")
        with self._connect() as conn:
            with conn.transaction():
                with conn.cursor() as cur:
                    cur.execute(
                        """
                        INSERT INTO obs_series (
                          station, sensor, source, provider_series_id, dataset, edition,
                          access_tier, retention_policy, synthetic, vertical_reference_json
                        ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s::jsonb)
                        ON CONFLICT (station, sensor, source) DO UPDATE SET
                          provider_series_id = COALESCE(EXCLUDED.provider_series_id, obs_series.provider_series_id),
                          dataset = EXCLUDED.dataset,
                          edition = EXCLUDED.edition
                        RETURNING series_id
                        """,
                        (
                            station,
                            sensor,
                            source,
                            provider_series_id,
                            dataset,
                            edition,
                            access_tier,
                            retention_policy,
                            bool(synthetic),
                            json.dumps(vertical_reference) if vertical_reference is not None else None,
                        ),
                    )
                    return int(cur.fetchone()[0])

    def put_batch(
        self,
        rows: list[dict[str, Any]],
        *,
        expected_units: dict[str, str] | None = None,
        access_tier: str = "public",
    ) -> dict[str, Any]:
        # Validate every row BEFORE opening SQL write transaction (atomic guarantee)
        prepared: list[tuple[tuple[str, str, str, str, str, int], dict[str, Any], str]] = []
        for raw in rows:
            row = dict(raw)
            validate_observation(row, allow_synthetic=(self.mode == "test"), expected_units=expected_units)
            enforce_source_access(row, access_tier=access_tier)
            if row.get("quality") == "withdrawn":
                row["withdrawn"] = True
            key = observation_identity_key(row)
            chash = compute_content_hash(row)
            prepared.append((key, row, chash))

        # Sort deterministically inside transaction lock acquisition so concurrent writers cannot deadlock
        sorted_items = sorted(prepared, key=lambda item: item[0])

        inserted = 0
        revised = 0
        unchanged = 0
        ranges: dict[str, list[datetime]] = {}
        invalidation_spans: dict[tuple[str, str, str], list[datetime]] = {}

        with self._connect() as conn:
            with conn.transaction():
                with conn.cursor() as cur:
                    series_cache: dict[tuple[str, str, str], int] = {}
                    for key, row, chash in sorted_items:
                        lock_tag = "|".join(str(part) for part in key)
                        cur.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))", (lock_tag,))

                        skey = (row["station"], row["sensor"], row["source"])
                        series_id = series_cache.get(skey)
                        if series_id is None:
                            cur.execute(
                                """
                                INSERT INTO obs_series (
                                  station, sensor, source, provider_series_id, dataset, edition,
                                  access_tier, retention_policy, synthetic, vertical_reference_json
                                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s::jsonb)
                                ON CONFLICT (station, sensor, source) DO UPDATE SET
                                  provider_series_id = COALESCE(EXCLUDED.provider_series_id, obs_series.provider_series_id),
                                  dataset = EXCLUDED.dataset,
                                  edition = EXCLUDED.edition
                                RETURNING series_id
                                """,
                                (
                                    row["station"],
                                    row["sensor"],
                                    row["source"],
                                    row.get("series"),
                                    row.get("dataset") or f"{row['source']}.{row['station']}",
                                    row.get("edition") or "2026-12-15.1",
                                    access_tier,
                                    "indefinite",
                                    bool(row.get("synthetic", False)),
                                    json.dumps(row["vertical_reference"])
                                    if row.get("vertical_reference") is not None
                                    else None,
                                ),
                            )
                            series_id = int(cur.fetchone()[0])
                            series_cache[skey] = series_id

                        obs_dt = parse_utc(row["observed_at"])
                        rev_iso = row.get("provider_revised_at") or row["observed_at"]
                        rev_dt = parse_utc(rev_iso)

                        cur.execute(
                            """
                            SELECT revision_num, content_hash, provider_revised_at, first_retrieved_at
                            FROM obs_revisions
                            WHERE series_id = %s AND kind = %s AND observed_at = %s AND interval_s = %s AND is_accepted = TRUE
                            LIMIT 1
                            """,
                            (series_id, row["kind"], row["observed_at"], int(row["interval_s"])),
                        )
                        existing = cur.fetchone()

                        if existing is None:
                            first_ret = row.get("first_retrieved_at") or row["retrieved_at"]
                            next_rev = 1
                            cur.execute(
                                """
                                INSERT INTO obs_revisions (
                                  series_id, kind, observed_at, interval_s, window_start_at, window_end_at,
                                  revision_num, content_hash, provider_revised_at, first_retrieved_at, last_retrieved_at,
                                  expires_at, values_json, units_json, quality, approval_status, qualifier,
                                  permitted_fields, mapping_version, attribution, vertical_reference_json,
                                  is_withdrawn, is_accepted
                                ) VALUES (
                                  %s, %s, %s, %s, %s, %s,
                                  %s, %s, %s, %s, %s,
                                  %s, %s::jsonb, %s::jsonb, %s, %s, %s,
                                  %s::jsonb, %s, %s, %s::jsonb,
                                  %s, TRUE
                                )
                                """,
                                (
                                    series_id,
                                    row["kind"],
                                    row["observed_at"],
                                    int(row["interval_s"]),
                                    row.get("window_start_at"),
                                    row.get("window_end_at"),
                                    next_rev,
                                    chash,
                                    rev_iso,
                                    first_ret,
                                    row["retrieved_at"],
                                    row.get("expires_at"),
                                    json.dumps(row["values"], sort_keys=True),
                                    json.dumps(row.get("units") or {}, sort_keys=True),
                                    row["quality"],
                                    row.get("approval_status"),
                                    row.get("qualifier"),
                                    json.dumps(sorted(row.get("permitted_fields") or [])),
                                    row.get("mapping_version") or f"{row['source']}-v1",
                                    row.get("attribution") or "Town of Provincetown",
                                    json.dumps(row["vertical_reference"])
                                    if row.get("vertical_reference") is not None
                                    else None,
                                    bool(row.get("withdrawn", False)),
                                ),
                            )
                            inserted += 1
                            reason = "withdrawal" if row.get("withdrawn") else "insert"
                        else:
                            prev_rev_num, prev_hash, prev_rev_at, first_ret = existing
                            prev_rev_dt = _parse_db_ts(prev_rev_at)
                            if chash == prev_hash or rev_dt < prev_rev_dt:
                                unchanged += 1
                                continue
                            cur.execute(
                                """
                                SELECT COALESCE(MAX(revision_num), 0)
                                FROM obs_revisions
                                WHERE series_id = %s AND kind = %s AND observed_at = %s AND interval_s = %s
                                """,
                                (series_id, row["kind"], row["observed_at"], int(row["interval_s"])),
                            )
                            next_rev = int(cur.fetchone()[0]) + 1
                            cur.execute(
                                """
                                UPDATE obs_revisions
                                SET is_accepted = FALSE
                                WHERE series_id = %s AND kind = %s AND observed_at = %s AND interval_s = %s AND is_accepted = TRUE
                                """,
                                (series_id, row["kind"], row["observed_at"], int(row["interval_s"])),
                            )
                            cur.execute(
                                """
                                INSERT INTO obs_revisions (
                                  series_id, kind, observed_at, interval_s, window_start_at, window_end_at,
                                  revision_num, content_hash, provider_revised_at, first_retrieved_at, last_retrieved_at,
                                  expires_at, values_json, units_json, quality, approval_status, qualifier,
                                  permitted_fields, mapping_version, attribution, vertical_reference_json,
                                  is_withdrawn, is_accepted
                                ) VALUES (
                                  %s, %s, %s, %s, %s, %s,
                                  %s, %s, %s, %s, %s,
                                  %s, %s::jsonb, %s::jsonb, %s, %s, %s,
                                  %s::jsonb, %s, %s, %s::jsonb,
                                  %s, TRUE
                                )
                                """,
                                (
                                    series_id,
                                    row["kind"],
                                    row["observed_at"],
                                    int(row["interval_s"]),
                                    row.get("window_start_at"),
                                    row.get("window_end_at"),
                                    next_rev,
                                    chash,
                                    rev_iso,
                                    first_ret,
                                    row["retrieved_at"],
                                    row.get("expires_at"),
                                    json.dumps(row["values"], sort_keys=True),
                                    json.dumps(row.get("units") or {}, sort_keys=True),
                                    row["quality"],
                                    row.get("approval_status"),
                                    row.get("qualifier"),
                                    json.dumps(sorted(row.get("permitted_fields") or [])),
                                    row.get("mapping_version") or f"{row['source']}-v1",
                                    row.get("attribution") or "Town of Provincetown",
                                    json.dumps(row["vertical_reference"])
                                    if row.get("vertical_reference") is not None
                                    else None,
                                    bool(row.get("withdrawn", False)),
                                ),
                            )
                            revised += 1
                            reason = "withdrawal" if row.get("withdrawn") else "revision"

                        b = ranges.setdefault(row["station"], [obs_dt, obs_dt])
                        b[0] = min(b[0], obs_dt)
                        b[1] = max(b[1], obs_dt)
                        inv_b = invalidation_spans.setdefault((row["station"], row["source"], reason), [obs_dt, obs_dt])
                        inv_b[0] = min(inv_b[0], obs_dt)
                        inv_b[1] = max(inv_b[1], obs_dt)

                    for (st, src, reason), (mn, mx) in sorted(invalidation_spans.items()):
                        cur.execute(
                            """
                            INSERT INTO obs_summary_invalidation (station, source, min_observed_at, max_observed_at, reason)
                            VALUES (%s, %s, %s, %s, %s)
                            """,
                            (
                                st,
                                src,
                                format_utc(mn, preserve_millis=True),
                                format_utc(mx, preserve_millis=True),
                                reason,
                            ),
                        )

        return {
            "inserted": inserted,
            "revised": revised,
            "unchanged": unchanged,
            "affected_ranges": [
                {
                    "station": st,
                    "min_observed_at": format_utc(b[0], preserve_millis=True),
                    "max_observed_at": format_utc(b[1], preserve_millis=True),
                }
                for st, b in sorted(ranges.items())
            ],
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
        params: list[Any] = [station, kind]
        sensor_clause = ""
        if sensor is not None:
            params.append(sensor)
            sensor_clause = "AND s.sensor = %s"

        with self._connect() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    f"""
                    SELECT DISTINCT ON (s.sensor)
                      s.station, s.sensor, s.source, s.provider_series_id, s.dataset, s.edition, s.synthetic,
                      r.kind, r.observed_at, r.interval_s, r.window_start_at, r.window_end_at,
                      r.revision_num, r.provider_revised_at, r.first_retrieved_at, r.last_retrieved_at,
                      r.expires_at, r.values_json, r.units_json, r.quality, r.approval_status, r.qualifier,
                      r.permitted_fields, r.mapping_version, r.attribution, r.vertical_reference_json, r.is_withdrawn
                    FROM obs_revisions r
                    JOIN obs_series s ON s.series_id = r.series_id
                    WHERE s.station = %s AND r.kind = %s AND r.is_accepted = TRUE AND r.is_withdrawn = FALSE {sensor_clause}
                    ORDER BY s.sensor ASC, r.observed_at DESC
                    """,
                    params,
                )
                rows = cur.fetchall()
                out: dict[str, dict[str, Any]] = {}
                for raw in rows:
                    obs = _row_to_observation(raw)
                    cur.execute(
                        """
                        SELECT COUNT(*)
                        FROM obs_revisions r
                        JOIN obs_series s ON s.series_id = r.series_id
                        WHERE s.station = %s AND s.sensor = %s AND s.source = %s
                          AND r.kind = %s AND r.observed_at = %s AND r.interval_s = %s
                        """,
                        (obs["station"], obs["sensor"], obs["source"], obs["kind"], obs["observed_at"], obs["interval_s"]),
                    )
                    rev_count = int(cur.fetchone()[0])
                    out[obs["sensor"]] = {
                        "observation": obs,
                        "freshness": check_freshness(
                            obs["observed_at"],
                            now=now_dt,
                            expires_at=obs.get("expires_at"),
                            max_age_seconds=max_age_seconds,
                        ),
                        "revisions": rev_count,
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

        clauses = [
            "s.station = %s",
            "r.observed_at > %s",
            "r.observed_at <= %s",
            "r.is_accepted = TRUE",
        ]
        params: list[Any] = [station, start, end]
        if not include_withdrawn:
            clauses.append("r.is_withdrawn = FALSE")
        if kind is not None:
            clauses.append("r.kind = %s")
            params.append(kind)
        if sensor is not None:
            clauses.append("s.sensor = %s")
            params.append(sensor)

        cov_clauses = [c for c in clauses]
        cov_params = list(params)
        if not include_withdrawn:
            cov_where = " AND ".join(cov_clauses)
        else:
            cov_where = " AND ".join(cov_clauses + ["r.is_withdrawn = FALSE"])

        if cursor_tuple is not None:
            clauses.append("(r.observed_at, s.sensor, r.kind, r.interval_s) > (%s, %s, %s, %s)")
            params.extend(cursor_tuple)

        where_sql = " AND ".join(clauses)
        params.append(limit + 1)

        with self._connect() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    f"""
                    SELECT
                      s.station, s.sensor, s.source, s.provider_series_id, s.dataset, s.edition, s.synthetic,
                      r.kind, r.observed_at, r.interval_s, r.window_start_at, r.window_end_at,
                      r.revision_num, r.provider_revised_at, r.first_retrieved_at, r.last_retrieved_at,
                      r.expires_at, r.values_json, r.units_json, r.quality, r.approval_status, r.qualifier,
                      r.permitted_fields, r.mapping_version, r.attribution, r.vertical_reference_json, r.is_withdrawn
                    FROM obs_revisions r
                    JOIN obs_series s ON s.series_id = r.series_id
                    WHERE {where_sql}
                    ORDER BY r.observed_at ASC, s.sensor ASC, r.kind ASC, r.interval_s ASC
                    LIMIT %s
                    """,
                    params,
                )
                fetched = cur.fetchall()
                has_more = len(fetched) > limit
                page = [_row_to_observation(r) for r in fetched[:limit]]
                next_cursor = (
                    encode_cursor(
                        page[-1]["observed_at"],
                        page[-1]["sensor"],
                        page[-1]["kind"],
                        int(page[-1]["interval_s"]),
                    )
                    if has_more
                    else None
                )

                cur.execute(
                    f"""
                    SELECT DISTINCT r.observed_at
                    FROM obs_revisions r
                    JOIN obs_series s ON s.series_id = r.series_id
                    WHERE {cov_where}
                    ORDER BY r.observed_at ASC
                    """,
                    cov_params,
                )
                distinct_times = [_parse_db_ts(r[0]) for r in cur.fetchall()]

        return {
            "rows": page,
            "next_cursor": next_cursor,
            "coverage": _build_coverage(start_dt, end_dt, distinct_times, expected_step_seconds),
        }

    def revisions_for(self, row: dict[str, Any]) -> list[dict[str, Any]]:
        with self._connect() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT
                      s.station, s.sensor, s.source, s.provider_series_id, s.dataset, s.edition, s.synthetic,
                      r.kind, r.observed_at, r.interval_s, r.window_start_at, r.window_end_at,
                      r.revision_num, r.provider_revised_at, r.first_retrieved_at, r.last_retrieved_at,
                      r.expires_at, r.values_json, r.units_json, r.quality, r.approval_status, r.qualifier,
                      r.permitted_fields, r.mapping_version, r.attribution, r.vertical_reference_json, r.is_withdrawn
                    FROM obs_revisions r
                    JOIN obs_series s ON s.series_id = r.series_id
                    WHERE s.station = %s AND s.sensor = %s AND s.source = %s
                      AND r.kind = %s AND r.observed_at = %s AND r.interval_s = %s
                    ORDER BY r.revision_num ASC
                    """,
                    (row["station"], row["sensor"], row["source"], row["kind"], row["observed_at"], int(row["interval_s"])),
                )
                return [_row_to_observation(r) for r in cur.fetchall()]

    def get_checkpoint(self, job_key: str) -> dict[str, Any] | None:
        with self._connect() as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT checkpoint_json FROM obs_checkpoints WHERE job_key = %s", (job_key,))
                rec = cur.fetchone()
                if rec is None:
                    return None
                return rec[0] if isinstance(rec[0], dict) else json.loads(rec[0])

    def set_checkpoint(self, job_key: str, payload: dict[str, Any]) -> None:
        with self._connect() as conn:
            with conn.transaction():
                with conn.cursor() as cur:
                    cur.execute(
                        """
                        INSERT INTO obs_checkpoints (job_key, checkpoint_json, updated_at)
                        VALUES (%s, %s::jsonb, NOW())
                        ON CONFLICT (job_key) DO UPDATE SET
                          checkpoint_json = EXCLUDED.checkpoint_json,
                          updated_at = NOW()
                        """,
                        (job_key, json.dumps(payload, sort_keys=True)),
                    )

    def acquire_lock(
        self,
        lock_key: str,
        owner_id: str,
        *,
        ttl_seconds: int = 300,
        now: datetime | None = None,
    ) -> bool:
        cur_dt = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
        exp_iso = format_utc(cur_dt + timedelta_seconds(ttl_seconds))
        now_iso = format_utc(cur_dt)
        with self._connect() as conn:
            with conn.transaction():
                with conn.cursor() as cur:
                    cur.execute(
                        """
                        INSERT INTO obs_locks (lock_key, owner_id, acquired_at, expires_at)
                        VALUES (%s, %s, %s, %s)
                        ON CONFLICT (lock_key) DO UPDATE SET
                          owner_id = EXCLUDED.owner_id,
                          acquired_at = EXCLUDED.acquired_at,
                          expires_at = EXCLUDED.expires_at
                        WHERE obs_locks.expires_at <= %s OR obs_locks.owner_id = %s
                        RETURNING owner_id
                        """,
                        (lock_key, owner_id, now_iso, exp_iso, now_iso, owner_id),
                    )
                    return cur.fetchone() is not None

    def release_lock(self, lock_key: str, owner_id: str) -> bool:
        with self._connect() as conn:
            with conn.transaction():
                with conn.cursor() as cur:
                    cur.execute(
                        "DELETE FROM obs_locks WHERE lock_key = %s AND owner_id = %s RETURNING lock_key",
                        (lock_key, owner_id),
                    )
                    return cur.fetchone() is not None

    def pending_invalidations(
        self, *, station: str | None = None, source: str | None = None
    ) -> list[dict[str, Any]]:
        clauses = ["status = 'pending'"]
        params: list[Any] = []
        if station is not None:
            clauses.append("station = %s")
            params.append(station)
        if source is not None:
            clauses.append("source = %s")
            params.append(source)
        where_sql = " AND ".join(clauses)
        with self._connect() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    f"""
                    SELECT invalidation_id, station, source, min_observed_at, max_observed_at, reason, status
                    FROM obs_summary_invalidation
                    WHERE {where_sql}
                    ORDER BY invalidation_id ASC
                    """,
                    params,
                )
                return [
                    {
                        "invalidation_id": int(r[0]),
                        "station": r[1],
                        "source": r[2],
                        "min_observed_at": _fmt_db_iso(r[3], preserve_millis=True),
                        "max_observed_at": _fmt_db_iso(r[4], preserve_millis=True),
                        "reason": r[5],
                        "status": r[6],
                    }
                    for r in cur.fetchall()
                ]

    def mark_invalidated(self, invalidation_ids: list[int]) -> int:
        if not invalidation_ids:
            return 0
        with self._connect() as conn:
            with conn.transaction():
                with conn.cursor() as cur:
                    cur.execute(
                        """
                        UPDATE obs_summary_invalidation
                        SET status = 'processed', processed_at = NOW()
                        WHERE invalidation_id = ANY(%s) AND status = 'pending'
                        """,
                        (list(invalidation_ids),),
                    )
                    return cur.rowcount or 0

    def put_summary(self, summary: dict[str, Any]) -> None:
        validate_summary(summary, allow_synthetic=(self.mode == "test"))
        with self._connect() as conn:
            with conn.transaction():
                with conn.cursor() as cur:
                    cur.execute(
                        """
                        INSERT INTO obs_summaries (
                          station, source, period_kind, period_label_eastern,
                          window_start_utc, window_end_utc, parent_edition, calculation_version,
                          summary_json, is_current, computed_at
                        ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s::jsonb, TRUE, NOW())
                        ON CONFLICT (station, source, period_kind, period_label_eastern, parent_edition, calculation_version)
                        DO UPDATE SET
                          window_start_utc = EXCLUDED.window_start_utc,
                          window_end_utc = EXCLUDED.window_end_utc,
                          summary_json = EXCLUDED.summary_json,
                          is_current = TRUE,
                          computed_at = NOW()
                        """,
                        (
                            summary["station"],
                            summary["source"],
                            summary["period_kind"],
                            summary["period_label_eastern"],
                            summary["window_start_utc"],
                            summary["window_end_utc"],
                            summary["parent_edition"],
                            summary["calculation_version"],
                            json.dumps(summary, sort_keys=True),
                        ),
                    )

    def list_summaries(
        self,
        station: str,
        *,
        period_kind: str | None = None,
        period_label_eastern: str | None = None,
    ) -> list[dict[str, Any]]:
        clauses = ["station = %s", "is_current = TRUE"]
        params: list[Any] = [station]
        if period_kind is not None:
            clauses.append("period_kind = %s")
            params.append(period_kind)
        if period_label_eastern is not None:
            clauses.append("period_label_eastern = %s")
            params.append(period_label_eastern)
        where_sql = " AND ".join(clauses)
        with self._connect() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    f"""
                    SELECT summary_json
                    FROM obs_summaries
                    WHERE {where_sql}
                    ORDER BY window_start_utc ASC, period_kind ASC, period_label_eastern ASC
                    """,
                    params,
                )
                return [r[0] if isinstance(r[0], dict) else json.loads(r[0]) for r in cur.fetchall()]

    def record_health_event(self, event: dict[str, Any]) -> None:
        validate_health_event(event)
        if self.mode == "live" and event.get("synthetic"):
            raise ValueError("Synthetic health event rejected in live mode")
        with self._connect() as conn:
            with conn.transaction():
                with conn.cursor() as cur:
                    cur.execute(
                        """
                        INSERT INTO obs_health_events (feed_id, station, source, status, synthetic, payload_json)
                        VALUES (%s, %s, %s, %s, %s, %s::jsonb)
                        """,
                        (
                            event["feed_id"],
                            event["station"],
                            "weatherlink" if "weather" in event["feed_id"] else "usgs",
                            event["status"],
                            bool(event["synthetic"]),
                            json.dumps(event, sort_keys=True),
                        ),
                    )

    def latest_health_events(self, *, station: str | None = None) -> dict[str, dict[str, Any]]:
        params: list[Any] = []
        where_clause = ""
        if station is not None:
            where_clause = "WHERE station = %s"
            params.append(station)
        with self._connect() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    f"""
                    SELECT DISTINCT ON (feed_id) payload_json
                    FROM obs_health_events
                    {where_clause}
                    ORDER BY feed_id ASC, recorded_at DESC, event_id DESC
                    """,
                    params,
                )
                out: dict[str, dict[str, Any]] = {}
                for (payload,) in cur.fetchall():
                    obj = payload if isinstance(payload, dict) else json.loads(payload)
                    out[obj["feed_id"]] = obj
                return out

    def stats(self) -> dict[str, int]:
        with self._connect() as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT COUNT(*) FROM obs_series")
                series_cnt = int(cur.fetchone()[0])
                cur.execute("SELECT COUNT(*) FROM obs_revisions WHERE is_accepted = TRUE")
                acc_cnt = int(cur.fetchone()[0])
                cur.execute("SELECT COUNT(*) FROM obs_revisions WHERE is_accepted = TRUE AND is_withdrawn = TRUE")
                wd_cnt = int(cur.fetchone()[0])
                cur.execute("SELECT COUNT(*) FROM obs_revisions")
                tot_rev = int(cur.fetchone()[0])
                cur.execute("SELECT COUNT(*) FROM obs_checkpoints")
                cp_cnt = int(cur.fetchone()[0])
                cur.execute("SELECT COUNT(*) FROM obs_summary_invalidation WHERE status = 'pending'")
                inv_cnt = int(cur.fetchone()[0])
                cur.execute("SELECT COUNT(*) FROM obs_summaries")
                sum_cnt = int(cur.fetchone()[0])
                cur.execute("SELECT COUNT(*) FROM obs_health_events")
                h_cnt = int(cur.fetchone()[0])
                return {
                    "series": series_cnt,
                    "accepted_rows": acc_cnt,
                    "withdrawn_rows": wd_cnt,
                    "total_revisions": tot_rev,
                    "checkpoints": cp_cnt,
                    "pending_invalidations": inv_cnt,
                    "summaries": sum_cnt,
                    "health_events": h_cnt,
                }


def timedelta_seconds(seconds: int):
    from datetime import timedelta

    return timedelta(seconds=seconds)
