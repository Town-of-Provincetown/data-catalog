"""Bounded restartable USGS MacMillan Pier backfill and revision reconciliation (#148)."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable

from observations.contract import (
    format_utc,
    observation_identity_key,
    parse_utc,
    validate_observation,
)
from observations.storage.memory_store import compute_content_hash, enforce_source_access
from products.water.usgs import (
    USGS_ATTRIBUTION,
    USGS_BEGIN_UTC,
    USGS_DATUM,
    USGS_PARAM_CODE,
    USGS_SERIES_ID,
    USGS_SITE_ID,
    USGS_STATISTIC_ID,
    USGS_UNIT,
    fetch_usgs_window,
    format_utc as format_usgs_utc,
    parse_iso_utc,
)

USGS_STATION_SLUG = "usgs-macmillan"
USGS_SENSOR_NAME = "gage_height"
USGS_DATASET_HISTORY = "water.history-usgs-macmillan"
DEFAULT_HISTORY_EDITION = "2026-12-15.1"
USGS_CADENCE_SHIFT_UTC = "2026-10-27T19:06:00Z"
LEGACY_CADENCE_LAST_UTC = "2026-10-27T14:30:00Z"

VALID_HISTORY_QUALITIES = frozenset({"approved", "provisional", "withdrawn", "missing", "suspect", "ok", "partial"})


def iter_utc_windows(
    start_utc: str,
    end_utc: str,
    *,
    window_days: int = 180,
) -> list[tuple[str, str]]:
    """Split [start_utc, end_utc] into bounded chronological UTC windows."""
    if window_days < 1 or window_days > 366:
        raise ValueError(f"window_days must be between 1 and 366, got {window_days}")
    start_dt = parse_iso_utc(start_utc)
    end_dt = parse_iso_utc(end_utc)
    if end_dt <= start_dt:
        raise ValueError(f"end_utc ({end_utc}) must be after start_utc ({start_utc})")

    windows: list[tuple[str, str]] = []
    cur = start_dt
    step = timedelta(days=window_days)
    while cur < end_dt:
        nxt = min(cur + step, end_dt)
        windows.append((format_usgs_utc(cur), format_usgs_utc(nxt)))
        cur = nxt
    return windows


def _to_archive_row(
    raw_row: dict[str, Any],
    *,
    history_edition: str = DEFAULT_HISTORY_EDITION,
    allow_synthetic: bool = False,
) -> dict[str, Any]:
    row = dict(raw_row)
    if not allow_synthetic and row.get("synthetic") is True:
        raise ValueError("Synthetic observation rejected in live USGS history backfill")
    if row.get("station") != USGS_STATION_SLUG or row.get("source") != "usgs":
        raise ValueError(f"Unexpected station/source in USGS history row: {row.get('station')}/{row.get('source')}")
    if row.get("series") not in (None, USGS_SERIES_ID):
        raise ValueError(f"Unexpected series {row.get('series')!r}; expected {USGS_SERIES_ID!r}")
    units = row.get("units") or {}
    if units.get("gage_height_ft_navd88") != USGS_UNIT:
        raise ValueError(f"Unexpected USGS history unit {units!r}; expected {USGS_UNIT!r}")
    vref = row.get("vertical_reference") or {}
    if vref.get("datum") != USGS_DATUM or vref.get("units") != USGS_UNIT:
        raise ValueError(f"Unexpected vertical_reference {vref!r}; expected {USGS_DATUM}/{USGS_UNIT}")
    quality = str(row.get("quality") or "").lower()
    if quality not in VALID_HISTORY_QUALITIES:
        raise ValueError(f"Unexpected quality {quality!r} in USGS history row")

    row["dataset"] = USGS_DATASET_HISTORY
    row["edition"] = history_edition
    row["kind"] = "archive"
    row["interval_s"] = 0
    row["window_start_at"] = None
    row["window_end_at"] = None
    row["synthetic"] = bool(allow_synthetic and row.get("synthetic"))
    return row


def validate_and_dedup_window_rows(
    rows: list[dict[str, Any]],
    *,
    window_start_utc: str,
    window_end_utc: str,
    history_edition: str = DEFAULT_HISTORY_EDITION,
    allow_synthetic: bool = False,
) -> list[dict[str, Any]]:
    """Validate source identity, UTC bounds, units, and deduplicate out-of-order/boundary duplicates."""
    w_start = parse_iso_utc(window_start_utc)
    w_end = parse_iso_utc(window_end_utc)
    by_key: dict[tuple[str, str, str, str, str, int], dict[str, Any]] = {}

    for raw in rows:
        obs_dt = parse_utc(raw["observed_at"])
        if obs_dt < w_start or obs_dt > w_end:
            raise ValueError(
                f"Observation {raw['observed_at']} outside bounded window [{window_start_utc}, {window_end_utc}]"
            )
        arch = _to_archive_row(raw, history_edition=history_edition, allow_synthetic=allow_synthetic)
        validate_observation(
            arch,
            allow_synthetic=allow_synthetic,
            expected_units={"gage_height_ft_navd88": USGS_UNIT},
        )
        key = observation_identity_key(arch)
        prev = by_key.get(key)
        if prev is None:
            by_key[key] = arch
        else:
            prev_rev = parse_utc(prev.get("provider_revised_at") or prev["observed_at"])
            new_rev = parse_utc(arch.get("provider_revised_at") or arch["observed_at"])
            if new_rev >= prev_rev:
                by_key[key] = arch

    return sorted(by_key.values(), key=lambda r: parse_utc(r["observed_at"]))


def _make_withdrawn_row(
    existing_row: dict[str, Any],
    *,
    retrieved_at: str,
    history_edition: str = DEFAULT_HISTORY_EDITION,
) -> dict[str, Any]:
    return {
        "version": 1,
        "dataset": USGS_DATASET_HISTORY,
        "edition": history_edition,
        "station": USGS_STATION_SLUG,
        "sensor": USGS_SENSOR_NAME,
        "source": "usgs",
        "series": existing_row.get("series") or USGS_SERIES_ID,
        "statistic": USGS_STATISTIC_ID,
        "kind": "archive",
        "observed_at": existing_row["observed_at"],
        "window_start_at": None,
        "window_end_at": None,
        "interval_s": 0,
        "retrieved_at": retrieved_at,
        "provider_revised_at": retrieved_at,
        "expires_at": existing_row.get("expires_at"),
        "values": {"gage_height_ft_navd88": None},
        "units": {"gage_height_ft_navd88": USGS_UNIT},
        "vertical_reference": {"datum": USGS_DATUM, "epoch": None, "units": USGS_UNIT, "positive": "up"},
        "quality": "withdrawn",
        "approval_status": "Withdrawn",
        "qualifier": existing_row.get("qualifier"),
        "permitted_fields": ["gage_height_ft_navd88"],
        "attribution": existing_row.get("attribution") or USGS_ATTRIBUTION,
        "mapping_version": existing_row.get("mapping_version") or "usgs-v1",
        "withdrawn": True,
        "synthetic": bool(existing_row.get("synthetic", False)),
    }


def _fast_pg_upsert_window(
    store: Any,
    rows: list[dict[str, Any]],
    *,
    window_start_utc: str,
    window_end_utc: str,
    detect_withdrawals: bool = False,
    retrieved_at: str | None = None,
    history_edition: str = DEFAULT_HISTORY_EDITION,
    prevalidated: bool = False,
) -> dict[str, Any]:
    """High-throughput batched transactional upsert matching PostgresObservationStore semantics."""
    allow_syn = store.mode == "test"
    prepared: list[tuple[tuple[str, str, str, str, str, int], dict[str, Any], str]] = []
    for raw in rows:
        row = dict(raw)
        if not prevalidated:
            validate_observation(row, allow_synthetic=allow_syn, expected_units={"gage_height_ft_navd88": USGS_UNIT})
        elif not allow_syn and (row.get("synthetic") is True or row.get("source") == "synthetic"):
            raise ValueError("Synthetic observation rejected in live storage mode")
        enforce_source_access(row, access_tier="public")
        if row.get("quality") == "withdrawn":
            row["withdrawn"] = True
        prepared.append((observation_identity_key(row), row, compute_content_hash(row)))

    ret_iso = retrieved_at or format_usgs_utc(datetime.now(timezone.utc))
    w_start_dt = parse_utc(window_start_utc)
    w_end_dt = parse_utc(window_end_utc)

    inserted = 0
    revised = 0
    unchanged = 0
    withdrawn = 0
    invalidation_spans: dict[str, list[datetime]] = {}
    affected_min: datetime | None = None
    affected_max: datetime | None = None

    def _track(obs_dt: datetime, reason: str) -> None:
        nonlocal affected_min, affected_max
        affected_min = obs_dt if affected_min is None else min(affected_min, obs_dt)
        affected_max = obs_dt if affected_max is None else max(affected_max, obs_dt)
        span = invalidation_spans.setdefault(reason, [obs_dt, obs_dt])
        span[0] = min(span[0], obs_dt)
        span[1] = max(span[1], obs_dt)

    with store._connect() as conn:
        with conn.transaction():
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))",
                    (f"{USGS_STATION_SLUG}|{USGS_SENSOR_NAME}|usgs|archive",),
                )
                sample_row = rows[0] if rows else None
                synthetic_flag = bool(sample_row.get("synthetic", False)) if sample_row else False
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
                        USGS_STATION_SLUG,
                        USGS_SENSOR_NAME,
                        "usgs",
                        USGS_SERIES_ID,
                        USGS_DATASET_HISTORY,
                        history_edition,
                        "public",
                        "indefinite",
                        synthetic_flag,
                        json.dumps({"datum": USGS_DATUM, "epoch": None, "units": USGS_UNIT, "positive": "up"}),
                    ),
                )
                series_id = int(cur.fetchone()[0])

                q_start = window_start_utc if detect_withdrawals else (rows[0]["observed_at"] if rows else window_start_utc)
                q_end = window_end_utc if detect_withdrawals else (rows[-1]["observed_at"] if rows else window_end_utc)

                cur.execute(
                    """
                    SELECT observed_at, interval_s, revision_num, content_hash, provider_revised_at,
                           first_retrieved_at, is_withdrawn, qualifier, mapping_version, attribution, expires_at
                    FROM obs_revisions
                    WHERE series_id = %s AND kind = 'archive'
                      AND observed_at >= %s AND observed_at <= %s
                      AND is_accepted = TRUE
                    """,
                    (series_id, q_start, q_end),
                )
                existing_map: dict[tuple[str, int], tuple[Any, ...]] = {}
                for rec in cur.fetchall():
                    obs_iso = format_utc(rec[0].astimezone(timezone.utc), preserve_millis=True)
                    existing_map[(obs_iso, int(rec[1]))] = rec

                insert_params: list[tuple[Any, ...]] = []
                revise_update_params: list[tuple[Any, ...]] = []
                revise_insert_params: list[tuple[Any, ...]] = []
                seen_obs_keys: set[tuple[str, int]] = set()

                for _key, row, chash in prepared:
                    obs_iso = format_utc(parse_utc(row["observed_at"]), preserve_millis=True)
                    interval_s = int(row["interval_s"])
                    obs_dt = parse_utc(obs_iso)
                    seen_obs_keys.add((obs_iso, interval_s))
                    rev_iso = row.get("provider_revised_at") or row["observed_at"]
                    rev_dt = parse_utc(rev_iso)

                    ex = existing_map.get((obs_iso, interval_s))
                    if ex is None:
                        first_ret = row.get("first_retrieved_at") or row["retrieved_at"]
                        insert_params.append(
                            (
                                series_id,
                                "archive",
                                row["observed_at"],
                                interval_s,
                                row.get("window_start_at"),
                                row.get("window_end_at"),
                                1,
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
                                row.get("mapping_version") or "usgs-v1",
                                row.get("attribution") or USGS_ATTRIBUTION,
                                json.dumps(row["vertical_reference"])
                                if row.get("vertical_reference") is not None
                                else None,
                                bool(row.get("withdrawn", False)),
                            )
                        )
                        inserted += 1
                        _track(obs_dt, "withdrawal" if row.get("withdrawn") else "insert")
                    else:
                        _obs_ts, _int_s, prev_rev_num, prev_hash, prev_rev_at, first_ret, _w, *_rest = ex
                        prev_rev_dt = prev_rev_at.astimezone(timezone.utc) if prev_rev_at.tzinfo else prev_rev_at.replace(tzinfo=timezone.utc)
                        if chash == prev_hash or rev_dt < prev_rev_dt:
                            unchanged += 1
                            continue
                        cur.execute(
                            """
                            SELECT COALESCE(MAX(revision_num), 0)
                            FROM obs_revisions
                            WHERE series_id = %s AND kind = 'archive' AND observed_at = %s AND interval_s = %s
                            """,
                            (series_id, row["observed_at"], interval_s),
                        )
                        next_rev = int(cur.fetchone()[0]) + 1
                        revise_update_params.append((series_id, "archive", row["observed_at"], interval_s))
                        revise_insert_params.append(
                            (
                                series_id,
                                "archive",
                                row["observed_at"],
                                interval_s,
                                row.get("window_start_at"),
                                row.get("window_end_at"),
                                next_rev,
                                chash,
                                rev_iso,
                                format_utc(first_ret.astimezone(timezone.utc)),
                                row["retrieved_at"],
                                row.get("expires_at"),
                                json.dumps(row["values"], sort_keys=True),
                                json.dumps(row.get("units") or {}, sort_keys=True),
                                row["quality"],
                                row.get("approval_status"),
                                row.get("qualifier"),
                                json.dumps(sorted(row.get("permitted_fields") or [])),
                                row.get("mapping_version") or "usgs-v1",
                                row.get("attribution") or USGS_ATTRIBUTION,
                                json.dumps(row["vertical_reference"])
                                if row.get("vertical_reference") is not None
                                else None,
                                bool(row.get("withdrawn", False)),
                            )
                        )
                        revised += 1
                        _track(obs_dt, "withdrawal" if row.get("withdrawn") else "revision")

                if detect_withdrawals:
                    for (obs_iso, interval_s), ex in sorted(existing_map.items()):
                        if (obs_iso, interval_s) in seen_obs_keys:
                            continue
                        _obs_ts, _int_s, prev_rev_num, _ph, prev_rev_at, first_ret, is_w, qual, mver, attr, exp_at = ex
                        if is_w:
                            continue
                        obs_dt = parse_utc(obs_iso)
                        # Only withdraw strictly inside authoritative window bounds (exclude edges to prevent fencepost removal)
                        if obs_dt <= w_start_dt or obs_dt >= w_end_dt:
                            continue
                        w_row = _make_withdrawn_row(
                            {
                                "observed_at": obs_iso,
                                "qualifier": qual,
                                "mapping_version": mver,
                                "attribution": attr,
                                "expires_at": format_utc(exp_at.astimezone(timezone.utc)) if exp_at else None,
                                "synthetic": synthetic_flag,
                            },
                            retrieved_at=ret_iso,
                            history_edition=history_edition,
                        )
                        first_ret_iso = format_utc(first_ret.astimezone(timezone.utc))
                        w_hash = compute_content_hash(w_row)
                        revise_update_params.append((series_id, "archive", obs_iso, interval_s))
                        revise_insert_params.append(
                            (
                                series_id,
                                "archive",
                                obs_iso,
                                interval_s,
                                None,
                                None,
                                int(prev_rev_num) + 1,
                                w_hash,
                                ret_iso,
                                first_ret_iso,
                                ret_iso,
                                w_row.get("expires_at"),
                                json.dumps(w_row["values"], sort_keys=True),
                                json.dumps(w_row["units"], sort_keys=True),
                                "withdrawn",
                                "Withdrawn",
                                qual,
                                json.dumps(["gage_height_ft_navd88"]),
                                mver or "usgs-v1",
                                attr or USGS_ATTRIBUTION,
                                json.dumps(w_row["vertical_reference"]),
                                True,
                            )
                        )
                        withdrawn += 1
                        _track(obs_dt, "withdrawal")

                if revise_update_params:
                    cur.executemany(
                        """
                        UPDATE obs_revisions
                        SET is_accepted = FALSE
                        WHERE series_id = %s AND kind = %s AND observed_at = %s AND interval_s = %s AND is_accepted = TRUE
                        """,
                        revise_update_params,
                    )
                all_inserts = insert_params + revise_insert_params
                if all_inserts:
                    cur.executemany(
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
                        all_inserts,
                    )
                for reason, (mn, mx) in sorted(invalidation_spans.items()):
                    cur.execute(
                        """
                        INSERT INTO obs_summary_invalidation (station, source, min_observed_at, max_observed_at, reason)
                        VALUES (%s, %s, %s, %s, %s)
                        """,
                        (USGS_STATION_SLUG, "usgs", mn, mx, reason),
                    )

    affected_ranges = (
        [
            {
                "station": USGS_STATION_SLUG,
                "min_observed_at": format_utc(affected_min, preserve_millis=True),
                "max_observed_at": format_utc(affected_max, preserve_millis=True),
            }
        ]
        if affected_min and affected_max
        else []
    )
    return {
        "inserted": inserted,
        "revised": revised,
        "unchanged": unchanged,
        "withdrawn": withdrawn,
        "affected_ranges": affected_ranges,
    }


def _persist_window_rows(
    store: Any,
    rows: list[dict[str, Any]],
    *,
    window_start_utc: str,
    window_end_utc: str,
    detect_withdrawals: bool = False,
    retrieved_at: str | None = None,
    history_edition: str = DEFAULT_HISTORY_EDITION,
    prevalidated: bool = False,
) -> dict[str, Any]:
    if hasattr(store, "_connect"):
        return _fast_pg_upsert_window(
            store,
            rows,
            window_start_utc=window_start_utc,
            window_end_utc=window_end_utc,
            detect_withdrawals=detect_withdrawals,
            retrieved_at=retrieved_at,
            history_edition=history_edition,
            prevalidated=prevalidated,
        )

    res = store.put_batch(rows, expected_units={"gage_height_ft_navd88": USGS_UNIT}) if rows else {
        "inserted": 0,
        "revised": 0,
        "unchanged": 0,
        "affected_ranges": [],
    }
    withdrawn_count = 0
    if detect_withdrawals:
        w_start_dt = parse_utc(window_start_utc)
        w_end_dt = parse_utc(window_end_utc)
        fetched_times = {format_utc(parse_utc(r["observed_at"]), preserve_millis=True) for r in rows}
        existing_slice = store.range(
            station=USGS_STATION_SLUG,
            start=window_start_utc,
            end=window_end_utc,
            kind="archive",
            sensor=USGS_SENSOR_NAME,
            limit=500,
        )
        all_existing = list(existing_slice["rows"])
        cursor = existing_slice.get("next_cursor")
        while cursor:
            nxt = store.range(
                station=USGS_STATION_SLUG,
                start=window_start_utc,
                end=window_end_utc,
                kind="archive",
                sensor=USGS_SENSOR_NAME,
                cursor=cursor,
                limit=500,
            )
            all_existing.extend(nxt["rows"])
            cursor = nxt.get("next_cursor")
        ret_iso = retrieved_at or format_usgs_utc(datetime.now(timezone.utc))
        to_withdraw = [
            _make_withdrawn_row(ex, retrieved_at=ret_iso, history_edition=history_edition)
            for ex in all_existing
            if ex["observed_at"] not in fetched_times
            and w_start_dt < parse_utc(ex["observed_at"]) < w_end_dt
        ]
        if to_withdraw:
            w_res = store.put_batch(to_withdraw, expected_units={"gage_height_ft_navd88": USGS_UNIT})
            withdrawn_count = w_res["revised"] + w_res["inserted"]
    return {
        "inserted": res["inserted"],
        "revised": res["revised"],
        "unchanged": res["unchanged"],
        "withdrawn": withdrawn_count,
        "affected_ranges": res.get("affected_ranges") or [],
    }


def backfill_usgs_history(
    store: Any,
    *,
    start_utc: str = USGS_BEGIN_UTC,
    end_utc: str | None = None,
    window_days: int = 180,
    limit: int = 10000,
    fetcher: Callable[[str, int], tuple[int, dict[str, str], bytes]] | None = None,
    job_key: str = "usgs-backfill",
    owner_id: str = "usgs-backfill-worker",
    history_edition: str = DEFAULT_HISTORY_EDITION,
    resume: bool = True,
    max_windows: int | None = None,
    detect_withdrawals: bool = False,
    allow_synthetic: bool = False,
    now_fn: Callable[[], datetime] | None = None,
) -> dict[str, Any]:
    """Import bounded restartable USGS MacMillan history windows with checkpoints."""
    target_end = end_utc or format_usgs_utc((now_fn or (lambda: datetime.now(timezone.utc)))())
    eff_start = start_utc

    checkpoint = store.get_checkpoint(job_key)
    if resume and checkpoint and checkpoint.get("next_start_utc"):
        cp_dt = parse_iso_utc(checkpoint["next_start_utc"])
        req_dt = parse_iso_utc(start_utc)
        end_dt = parse_iso_utc(target_end)
        if cp_dt >= end_dt:
            return {
                "job_key": job_key,
                "status": "already_complete",
                "windows_processed": 0,
                "inserted": 0,
                "revised": 0,
                "unchanged": 0,
                "withdrawn": 0,
                "checkpoint": checkpoint,
            }
        if cp_dt > req_dt:
            eff_start = format_usgs_utc(cp_dt)

    windows = iter_utc_windows(eff_start, target_end, window_days=window_days)
    if max_windows is not None:
        windows = windows[:max_windows]

    if not store.acquire_lock(job_key, owner_id, ttl_seconds=900):
        raise RuntimeError(f"Lock held for {job_key}; refusing concurrent overlapping backfill")

    totals = {"inserted": 0, "revised": 0, "unchanged": 0, "withdrawn": 0}
    windows_processed = 0
    last_cp = checkpoint
    try:
        for w_start, w_end in windows:
            fetched = fetch_usgs_window(
                w_start,
                w_end,
                limit=limit,
                fetcher=fetcher,
                allow_synthetic=allow_synthetic,
                now_fn=now_fn,
            )
            cleaned = validate_and_dedup_window_rows(
                fetched["rows"],
                window_start_utc=w_start,
                window_end_utc=w_end,
                history_edition=history_edition,
                allow_synthetic=allow_synthetic,
            )
            ret_iso = format_usgs_utc((now_fn or (lambda: datetime.now(timezone.utc)))())
            res = _persist_window_rows(
                store,
                cleaned,
                window_start_utc=w_start,
                window_end_utc=w_end,
                detect_withdrawals=detect_withdrawals,
                retrieved_at=ret_iso,
                history_edition=history_edition,
                prevalidated=True,
            )
            for k in totals:
                totals[k] += int(res.get(k, 0))
            windows_processed += 1
            last_cp = {
                "job_key": job_key,
                "start_utc": start_utc,
                "next_start_utc": w_end,
                "target_end_utc": target_end,
                "last_window": {"start_utc": w_start, "end_utc": w_end, "pages": fetched["pages"], "rows": len(cleaned)},
                "completed": w_end == target_end,
            }
            store.set_checkpoint(job_key, last_cp)
    finally:
        store.release_lock(job_key, owner_id)

    return {
        "job_key": job_key,
        "status": "completed" if last_cp and last_cp.get("completed") else "partial",
        "windows_processed": windows_processed,
        **totals,
        "checkpoint": last_cp,
    }


def reconcile_older_revisions(
    store: Any,
    *,
    lookback_days: int = 30,
    end_utc: str | None = None,
    window_days: int = 30,
    limit: int = 10000,
    fetcher: Callable[[str, int], tuple[int, dict[str, str], bytes]] | None = None,
    job_key: str = "usgs-reconcile",
    owner_id: str = "usgs-reconcile-worker",
    history_edition: str = DEFAULT_HISTORY_EDITION,
    detect_withdrawals: bool = True,
    allow_synthetic: bool = False,
    now_fn: Callable[[], datetime] | None = None,
) -> dict[str, Any]:
    """Re-fetch historical windows older than the 60-min live overlap to capture approvals, corrections & withdrawals."""
    now_dt = (now_fn or (lambda: datetime.now(timezone.utc)))()
    end_dt = parse_iso_utc(end_utc) if end_utc else now_dt
    start_dt = max(parse_iso_utc(USGS_BEGIN_UTC), end_dt - timedelta(days=lookback_days))
    result = backfill_usgs_history(
        store,
        start_utc=format_usgs_utc(start_dt),
        end_utc=format_usgs_utc(end_dt),
        window_days=window_days,
        limit=limit,
        fetcher=fetcher,
        job_key=job_key,
        owner_id=owner_id,
        history_edition=history_edition,
        resume=False,
        detect_withdrawals=detect_withdrawals,
        allow_synthetic=allow_synthetic,
        now_fn=now_fn,
    )
    result["strategy"] = {
        "purpose": "Reconcile USGS Provisional->Approved transitions, datum/stage corrections, and upstream withdrawals older than the 60m live overlap.",
        "tiers": [
            {"schedule": "every 6h", "lookback_days": 30, "window_days": 30},
            {"schedule": "weekly Sunday", "lookback_days": 180, "window_days": 90},
            {"schedule": "monthly", "lookback_days": 365, "window_days": 180},
        ],
    }
    return result


def audit_coverage_and_gaps(
    store: Any,
    *,
    start_utc: str = USGS_BEGIN_UTC,
    end_utc: str | None = None,
) -> dict[str, Any]:
    """Audit distinct archive timestamps, 15m->6m cadence shift, longer intervals, quality mix, and sign counts."""
    end_iso = end_utc or format_usgs_utc(datetime.now(timezone.utc))
    shift_dt = parse_utc(USGS_CADENCE_SHIFT_UTC)

    rows_meta: list[tuple[datetime, float | None, str, bool]] = []
    if hasattr(store, "_connect"):
        with store._connect() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT r.observed_at,
                           (r.values_json->>'gage_height_ft_navd88')::double precision,
                           r.quality,
                           r.is_withdrawn
                    FROM obs_revisions r
                    JOIN obs_series s ON s.series_id = r.series_id
                    WHERE s.station = %s AND s.sensor = %s AND s.source = 'usgs'
                      AND r.kind = 'archive' AND r.is_accepted = TRUE
                      AND r.observed_at >= %s AND r.observed_at <= %s
                    ORDER BY r.observed_at ASC
                    """,
                    (USGS_STATION_SLUG, USGS_SENSOR_NAME, start_utc, end_iso),
                )
                for obs_at, val, qual, is_w in cur.fetchall():
                    dt = obs_at.astimezone(timezone.utc) if obs_at.tzinfo else obs_at.replace(tzinfo=timezone.utc)
                    rows_meta.append((dt, val, str(qual), bool(is_w)))
    else:
        cursor = None
        start_bound_dt = parse_utc(start_utc)
        range_start = format_utc(start_bound_dt - timedelta(seconds=1))
        while True:
            page = store.range(
                station=USGS_STATION_SLUG,
                start=range_start,
                end=end_iso,
                kind="archive",
                sensor=USGS_SENSOR_NAME,
                cursor=cursor,
                limit=500,
                include_withdrawn=True,
            )
            for r in page["rows"]:
                r_dt = parse_utc(r["observed_at"])
                if r_dt < start_bound_dt:
                    continue
                val = (r.get("values") or {}).get("gage_height_ft_navd88")
                rows_meta.append((r_dt, val, str(r["quality"]), bool(r.get("withdrawn"))))
            cursor = page.get("next_cursor")
            if not cursor:
                break

    active = [item for item in rows_meta if not item[3]]
    withdrawn_count = sum(1 for item in rows_meta if item[3])
    negative_count = sum(1 for _, v, _, is_w in rows_meta if not is_w and v is not None and v < 0)
    zero_count = sum(1 for _, v, _, is_w in rows_meta if not is_w and v is not None and v == 0)
    quality_counts: dict[str, int] = {}
    for _, _, q, _ in rows_meta:
        quality_counts[q] = quality_counts.get(q, 0) + 1

    longer_intervals: list[dict[str, Any]] = []
    cadence_shifts: list[dict[str, Any]] = []
    for i in range(1, len(active)):
        prev_dt, prev_val, _, _ = active[i - 1]
        cur_dt, cur_val, _, _ = active[i]
        delta_s = int((cur_dt - prev_dt).total_seconds())
        expected_s = 360 if cur_dt >= shift_dt else 900
        if prev_dt < shift_dt <= cur_dt and delta_s != 900 and delta_s != 360:
            cadence_shifts.append(
                {
                    "before_utc": format_utc(prev_dt),
                    "after_utc": format_utc(cur_dt),
                    "gap_seconds": delta_s,
                    "from_step_s": 900,
                    "to_step_s": 360,
                }
            )
        if delta_s > expected_s:
            longer_intervals.append(
                {
                    "start_utc": format_utc(prev_dt),
                    "end_utc": format_utc(cur_dt),
                    "gap_seconds": delta_s,
                    "expected_step_seconds": expected_s,
                    "missing_intervals": max(0, (delta_s // expected_s) - 1),
                }
            )

    return {
        "station": USGS_STATION_SLUG,
        "site_id": USGS_SITE_ID,
        "series_id": USGS_SERIES_ID,
        "parameter_code": USGS_PARAM_CODE,
        "statistic_id": USGS_STATISTIC_ID,
        "unit": USGS_UNIT,
        "datum": USGS_DATUM,
        "start_utc": start_utc,
        "end_utc": end_iso,
        "total_distinct_timestamps": len(active),
        "withdrawn_count": withdrawn_count,
        "negative_count": negative_count,
        "zero_count": zero_count,
        "quality_counts": quality_counts,
        "first_observed_at": format_utc(active[0][0]) if active else None,
        "last_observed_at": format_utc(active[-1][0]) if active else None,
        "longer_intervals_count": len(longer_intervals),
        "longer_intervals": longer_intervals,
        "cadence_shifts": cadence_shifts,
    }


def export_verified_slice_digest(
    store: Any,
    *,
    start_utc: str,
    end_utc: str,
    out_path: Path,
) -> dict[str, Any]:
    """Write ordered canonical JSON lines slice to out_path and return count + sha256."""
    rows: list[dict[str, Any]] = []
    cursor = None
    while True:
        page = store.range(
            station=USGS_STATION_SLUG,
            start=start_utc,
            end=end_utc,
            kind="archive",
            sensor=USGS_SENSOR_NAME,
            cursor=cursor,
            limit=500,
        )
        rows.extend(page["rows"])
        cursor = page.get("next_cursor")
        if not cursor:
            break

    out_path.parent.mkdir(parents=True, exist_ok=True)
    lines = [
        json.dumps(
            {
                "observed_at": r["observed_at"],
                "gage_height_ft_navd88": (r.get("values") or {}).get("gage_height_ft_navd88"),
                "quality": r["quality"],
                "approval_status": r.get("approval_status"),
                "revision_id": r.get("revision_id"),
            },
            separators=(",", ":"),
            sort_keys=True,
        )
        for r in rows
    ]
    payload = ("\n".join(lines) + ("\n" if lines else "")).encode("utf-8")
    out_path.write_bytes(payload)
    return {
        "start_utc": start_utc,
        "end_utc": end_utc,
        "row_count": len(rows),
        "sha256": hashlib.sha256(payload).hexdigest(),
    }


def register_usgs_history_jobs(register_fn: Callable[[str, Callable[..., dict[str, Any]]], None]) -> None:
    """Register usgs-backfill and usgs-reconcile handlers on Railway job_runner."""

    def _run_backfill(*, mode: str = "live", store: Any = None, **kwargs: Any) -> dict[str, Any]:
        if mode == "fixture":
            return {"job": "usgs-backfill", "mode": "fixture", "status": "ok"}
        if store is None:
            raise ValueError("Live usgs-backfill requires a connected store")
        return backfill_usgs_history(store, **kwargs)

    def _run_reconcile(*, mode: str = "live", store: Any = None, **kwargs: Any) -> dict[str, Any]:
        if mode == "fixture":
            return {"job": "usgs-reconcile", "mode": "fixture", "status": "ok"}
        if store is None:
            raise ValueError("Live usgs-reconcile requires a connected store")
        return reconcile_older_revisions(store, **kwargs)

    register_fn("usgs-backfill", _run_backfill)
    register_fn("usgs-reconcile", _run_reconcile)


def _open_store(dsn: str | None) -> Any:
    if dsn:
        from observations.storage.pg_store import PostgresObservationStore

        return PostgresObservationStore(dsn, mode="live")
    from observations.storage.memory_store import MemoryObservationArchiveStore

    return MemoryObservationArchiveStore(mode="live")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="USGS MacMillan Pier historical backfill & reconciliation CLI")
    sub = parser.add_subparsers(dest="cmd", required=True)

    for name in ("backfill", "reconcile", "audit"):
        sp = sub.add_parser(name)
        sp.add_argument("--dsn", default=os.environ.get("DATABASE_URL") or os.environ.get("OBS_USGS_BACKFILL_DSN"))
        sp.add_argument("--start", default=USGS_BEGIN_UTC)
        sp.add_argument("--end", default=None)
        if name == "backfill":
            sp.add_argument("--window-days", type=int, default=180)
            sp.add_argument("--limit", type=int, default=10000)
            sp.add_argument("--no-resume", action="store_true")
            sp.add_argument("--max-windows", type=int, default=None)
        elif name == "reconcile":
            sp.add_argument("--lookback-days", type=int, default=30)
            sp.add_argument("--window-days", type=int, default=30)
            sp.add_argument("--limit", type=int, default=10000)
            sp.add_argument("--no-withdrawals", action="store_true")

    args = parser.parse_args(argv)
    store = _open_store(args.dsn)
    if args.cmd == "backfill":
        out = backfill_usgs_history(
            store,
            start_utc=args.start,
            end_utc=args.end,
            window_days=args.window_days,
            limit=args.limit,
            resume=not args.no_resume,
            max_windows=args.max_windows,
        )
    elif args.cmd == "reconcile":
        out = reconcile_older_revisions(
            store,
            lookback_days=args.lookback_days,
            end_utc=args.end,
            window_days=args.window_days,
            limit=args.limit,
            detect_withdrawals=not args.no_withdrawals,
        )
    else:
        out = audit_coverage_and_gaps(store, start_utc=args.start, end_utc=args.end)
    print(json.dumps(out, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
