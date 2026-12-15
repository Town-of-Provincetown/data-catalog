"""Pluggable provider adapters and station/dataset permission registry (#144)."""

from __future__ import annotations

import csv
import hashlib
import io
import json
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Protocol

from observations.contract import (
    check_freshness,
    format_utc,
    parse_utc,
    validate_history_response,
    validate_station,
)

from .redaction import RESTRICTED_FIELD_NAMES, sanitize_public_observation


@dataclass(frozen=True)
class DatasetPolicy:
    dataset_id: str
    edition: str
    station: str
    kind: str  # "station" | "observed" | "history" | "summary"
    status: str  # "approved" | "candidate" | "excluded"
    access: str  # "public" | "staff-only" | "restricted" | "reference-only"
    allowed_fields: tuple[str, ...]
    max_age_seconds: int | None = None
    cadence_seconds: int | None = None
    parent_edition: str | None = None


class ProviderAdapter(Protocol):
    """Protocol letting provider modules attach custom readers without editing the router."""

    def get_latest(self, station: str, *, now: datetime, sensor: str | None = None) -> dict[str, Any]:
        ...

    def get_history(
        self,
        station: str,
        *,
        start: str,
        end: str,
        kind: str | None,
        sensor: str | None,
        cursor: str | None,
        limit: int,
        now: datetime,
    ) -> dict[str, Any]:
        ...

    def get_summaries(
        self,
        station: str,
        *,
        period_kind: str | None,
        period_label_eastern: str | None,
    ) -> list[dict[str, Any]]:
        ...


class StoreProviderAdapter:
    """Default read-only adapter reading directly from #143 PostgreSQL or memory store (0 upstream calls)."""

    def __init__(
        self,
        store: Any,
        *,
        station_meta: dict[str, Any],
        dataset_policies: dict[str, DatasetPolicy],
        allow_synthetic: bool = False,
        expected_step_seconds: int | None = None,
    ) -> None:
        self.store = store
        self.station_meta = station_meta
        self.dataset_policies = dataset_policies
        self.allow_synthetic = allow_synthetic
        self.expected_step_seconds = expected_step_seconds

    def _allowed_fields_for(self, dataset_id: str | None, default_fields: list[str] | None = None) -> set[str]:
        if dataset_id and dataset_id in self.dataset_policies:
            return set(self.dataset_policies[dataset_id].allowed_fields)
        sensor_fields: set[str] = set(default_fields or [])
        for s in self.station_meta.get("sensors") or []:
            sensor_fields.update(s.get("permitted_fields") or [])
        return sensor_fields - RESTRICTED_FIELD_NAMES

    def _max_age_for(self, sensor_name: str, ds_policy: DatasetPolicy | None) -> int | None:
        for s in self.station_meta.get("sensors") or []:
            if s.get("sensor") == sensor_name and s.get("max_age_seconds"):
                return int(s["max_age_seconds"])
        return ds_policy.max_age_seconds if ds_policy else None

    def get_latest(
        self,
        station: str,
        *,
        now: datetime,
        sensor: str | None = None,
        ds_policy: DatasetPolicy | None = None,
    ) -> dict[str, Any]:
        now_utc = now.astimezone(timezone.utc)
        raw_latest = self.store.latest(station, kind="current", now=now_utc, sensor=sensor)
        sensors_out: dict[str, Any] = {}
        statuses: list[str] = []

        expected_sensors = [s["sensor"] for s in self.station_meta.get("sensors") or []]
        if sensor is not None:
            expected_sensors = [s for s in expected_sensors if s == sensor]

        for sensor_name in expected_sensors:
            entry = raw_latest.get(sensor_name)
            max_age = self._max_age_for(sensor_name, ds_policy)
            if not entry:
                statuses.append("missing")
                sensors_out[sensor_name] = {
                    "sensor": sensor_name,
                    "status": "missing",
                    "stale": True,
                    "observed_at": None,
                    "retrieved_at": None,
                    "expires_at": None,
                    "age_seconds": None,
                    "max_age_seconds": max_age,
                    "values": {},
                    "units": {},
                    "quality": "missing",
                }
                continue

            obs = sanitize_public_observation(
                entry["observation"],
                allowed_fields=self._allowed_fields_for(
                    entry["observation"].get("dataset"),
                    entry["observation"].get("permitted_fields"),
                ),
                allow_synthetic=self.allow_synthetic,
            )
            fresh = check_freshness(
                obs["observed_at"],
                now=now_utc,
                expires_at=obs.get("expires_at"),
                max_age_seconds=max_age,
            )
            if fresh.get("clock_skew_rejected"):
                eff_status = "unavailable"
            elif fresh["stale"]:
                eff_status = "stale"
            elif obs["quality"] in ("partial", "missing", "suspect"):
                eff_status = "partial"
            else:
                eff_status = "fresh"
            statuses.append(eff_status)
            sensors_out[sensor_name] = {
                "sensor": sensor_name,
                "status": eff_status,
                "stale": fresh["stale"],
                "observed_at": obs["observed_at"],
                "retrieved_at": obs["retrieved_at"],
                "provider_revised_at": obs.get("provider_revised_at"),
                "expires_at": obs.get("expires_at"),
                "age_seconds": fresh["age_seconds"],
                "max_age_seconds": max_age,
                "values": obs["values"],
                "units": obs.get("units") or {},
                "vertical_reference": obs.get("vertical_reference"),
                "approval_status": obs.get("approval_status"),
                "qualifier": obs.get("qualifier"),
                "quality": obs["quality"],
                "revisions": entry.get("revisions", 1),
            }

        if not statuses or all(s == "missing" for s in statuses):
            overall = "unavailable"
        elif all(s == "fresh" for s in statuses):
            overall = "fresh"
        elif all(s in ("stale", "unavailable", "missing") for s in statuses):
            overall = "stale"
        else:
            overall = "partial"

        health_events = self.store.latest_health_events(station=station)
        upstream_offline = any(
            ev.get("status") == "provider_failure" for ev in health_events.values()
        )
        return {
            "version": 1,
            "station": station,
            "dataset": ds_policy.dataset_id if ds_policy else self.station_meta["dataset"],
            "edition": ds_policy.edition if ds_policy else self.station_meta["edition"],
            "data_kind": "observation",
            "evaluated_at": format_utc(now_utc),
            "status": overall,
            "upstream_offline": upstream_offline,
            "attribution": self.station_meta["attribution"],
            "vertical_datum": self.station_meta.get("vertical_datum"),
            "sensors": sensors_out,
        }

    def get_history(
        self,
        station: str,
        *,
        start: str,
        end: str,
        kind: str | None,
        sensor: str | None,
        cursor: str | None,
        limit: int,
        now: datetime,
        ds_policy: DatasetPolicy | None = None,
    ) -> dict[str, Any]:
        step_s = (
            ds_policy.cadence_seconds
            if ds_policy and ds_policy.cadence_seconds
            else self.expected_step_seconds
        )
        res = self.store.range(
            station=station,
            start=start,
            end=end,
            kind=kind,
            sensor=sensor,
            cursor=cursor,
            limit=limit,
            include_withdrawn=False,
            expected_step_seconds=step_s,
        )
        sanitized_rows = [
            sanitize_public_observation(
                r,
                allowed_fields=self._allowed_fields_for(r.get("dataset"), r.get("permitted_fields")),
                allow_synthetic=self.allow_synthetic,
            )
            for r in res["rows"]
        ]

        now_utc = now.astimezone(timezone.utc)
        health_events = self.store.latest_health_events(station=station)
        upstream_offline = any(
            ev.get("status") == "provider_failure" for ev in health_events.values()
        )

        # Evaluate freshness against the latest matching row when present
        if sanitized_rows:
            last_obs = sanitized_rows[-1]
            max_age = ds_policy.max_age_seconds if ds_policy else None
            fresh = check_freshness(
                last_obs["observed_at"],
                now=now_utc,
                expires_at=last_obs.get("expires_at"),
                max_age_seconds=max_age,
            )
            f_status = "archived" if last_obs["kind"] == "archive" else ("stale" if fresh["stale"] else "fresh")
            f_age = fresh["age_seconds"]
            f_exp = last_obs.get("expires_at")
        else:
            f_status = "missing"
            f_age = None
            f_exp = None

        payload = {
            "version": 1,
            "station": station,
            "dataset": ds_policy.dataset_id if ds_policy else self.station_meta["dataset"],
            "edition": ds_policy.edition if ds_policy else self.station_meta["edition"],
            "window": {
                "start": format_utc(parse_utc(start), preserve_millis=True),
                "end": format_utc(parse_utc(end), preserve_millis=True),
                "semantics": "(start, end]",
                "timezone_display": "America/New_York",
            },
            "rows": sanitized_rows,
            "next_cursor": res["next_cursor"],
            "coverage": res["coverage"],
            "freshness": {
                "evaluated_at": format_utc(now_utc),
                "status": f_status,
                "age_seconds": f_age,
                "expires_at": f_exp,
                "upstream_offline": upstream_offline,
            },
            "access": "public" if self.station_meta["access"] == "public" else "reference-only",
            "attribution": self.station_meta["attribution"],
        }
        validate_history_response(payload, allow_synthetic=self.allow_synthetic)
        return payload

    def get_summaries(
        self,
        station: str,
        *,
        period_kind: str | None,
        period_label_eastern: str | None,
    ) -> list[dict[str, Any]]:
        rows = self.store.list_summaries(
            station,
            period_kind=period_kind,
            period_label_eastern=period_label_eastern,
        )
        if not self.allow_synthetic:
            return [r for r in rows if not r.get("synthetic") and r.get("source") != "synthetic"]
        return rows


@dataclass
class StationRegistration:
    station: str
    metadata: dict[str, Any]
    adapter: Any
    policies: dict[str, DatasetPolicy] = field(default_factory=dict)  # keyed by logical dataset_id
    role_map: dict[str, str] = field(default_factory=dict)  # "latest"|"history"|"summaries"|"exports" -> dataset_id


class StationRegistry:
    """Registry holding configured stations, dataset access policies, and provider adapters."""

    def __init__(self) -> None:
        self._stations: dict[str, StationRegistration] = {}
        self._by_dataset: dict[str, tuple[str, DatasetPolicy]] = {}

    def register_provider(
        self,
        station_meta: dict[str, Any],
        *,
        adapter: Any,
        policies: list[DatasetPolicy],
        role_map: dict[str, str],
    ) -> None:
        meta = dict(station_meta)
        # Ensure discovery never exposes candidate links as live endpoints
        is_approved_public = meta.get("status") == "approved" and meta.get("access") == "public"
        if not is_approved_public:
            links = dict(meta.get("links") or {})
            for link_key in ("latest", "history", "summaries", "exports"):
                links[link_key] = None
            meta["links"] = links
        validate_station(meta)

        st_id = meta["station"]
        pol_map = {p.dataset_id: p for p in policies}
        reg = StationRegistration(
            station=st_id,
            metadata=meta,
            adapter=adapter,
            policies=pol_map,
            role_map=dict(role_map),
        )
        self._stations[st_id] = reg
        for p in policies:
            self._by_dataset[p.dataset_id] = (st_id, p)

    def list_public_stations(self) -> list[dict[str, Any]]:
        out = []
        for reg in sorted(self._stations.values(), key=lambda r: r.station):
            m = reg.metadata
            if m["access"] == "restricted" or m["status"] == "excluded":
                continue
            out.append(m)
        return out

    def get_station(self, station: str) -> StationRegistration | None:
        return self._stations.get(station)

    def get_dataset(self, dataset_id: str) -> tuple[StationRegistration, DatasetPolicy] | None:
        hit = self._by_dataset.get(dataset_id)
        if not hit:
            return None
        st_id, pol = hit
        return self._stations[st_id], pol


def render_export_csv(rows: list[dict[str, Any]], *, station: str, dataset: str, attribution: str) -> tuple[str, str]:
    buf = io.StringIO()
    value_keys = sorted({k for r in rows for k in (r.get("values") or {}).keys() if k not in RESTRICTED_FIELD_NAMES})
    header = [
        "station",
        "sensor",
        "kind",
        "observed_at",
        "window_start_at",
        "window_end_at",
        "interval_s",
        "quality",
        "approval_status",
        "revision_id",
        "attribution",
        *value_keys,
    ]
    buf.write(f"# dataset={dataset} station={station} attribution=\"{attribution}\"\n")
    writer = csv.writer(buf, lineterminator="\n")
    writer.writerow(header)
    for r in rows:
        vals = r.get("values") or {}
        writer.writerow(
            [
                r["station"],
                r["sensor"],
                r["kind"],
                r["observed_at"],
                r.get("window_start_at") or "",
                r.get("window_end_at") or "",
                r["interval_s"],
                r["quality"],
                r.get("approval_status") or "",
                r.get("revision_id") or 1,
                attribution,
                *[vals.get(k, "") if vals.get(k) is not None else "" for k in value_keys],
            ]
        )
    text = buf.getvalue()
    sha = hashlib.sha256(text.encode("utf-8")).hexdigest()
    return text, sha


def render_export_json(
    history_payload: dict[str, Any], *, dataset: str, attribution: str
) -> tuple[str, str]:
    doc = {
        "schema_version": 1,
        "dataset": dataset,
        "edition": history_payload["edition"],
        "station": history_payload["station"],
        "window": history_payload["window"],
        "attribution": attribution,
        "coverage": history_payload["coverage"],
        "rows": history_payload["rows"],
    }
    text = json.dumps(doc, indent=2, sort_keys=False) + "\n"
    sha = hashlib.sha256(text.encode("utf-8")).hexdigest()
    return text, sha
