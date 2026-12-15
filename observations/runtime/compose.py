"""Service composition, source kill switches, fixture isolation guardrails, and API rollback (#147)."""

from __future__ import annotations

import os
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from forecast.monitor import evaluate_observation_suite
from observations.api.app import ObservationAPI, build_default_api
from observations.api.handlers import DatasetPolicy, StoreProviderAdapter
from observations.api.rate_limit import RateLimiter
from observations.providers.usgs.current import USGS_MAX_AGE_SECONDS, default_usgs_station_meta
from observations.storage.memory_store import MemoryObservationArchiveStore

REPO_ROOT = Path(__file__).resolve().parents[2]
PROTECTED_REPO_DIRS = (
    REPO_ROOT / "releases",
    REPO_ROOT / "browser" / "data",
    REPO_ROOT / "products",
    REPO_ROOT / "inventory",
    REPO_ROOT / "policy",
)


def _env_bool(mapping: dict[str, str], key: str, default: bool) -> bool:
    raw = mapping.get(key)
    if raw is None:
        return default
    return raw.strip().lower() in ("1", "true", "yes", "on")


def parse_runtime_config(env: dict[str, str] | None = None) -> dict[str, Any]:
    src = env if env is not None else dict(os.environ)
    env_mode = src.get("OBS_ENV", "development").strip().lower()
    fixture_mode = _env_bool(src, "OBS_FIXTURE_MODE", False)
    return {
        "env_mode": env_mode,
        "fixture_mode": fixture_mode,
        "enable_usgs": _env_bool(src, "OBS_ENABLE_USGS", True),
        "enable_weatherlink": _env_bool(src, "OBS_ENABLE_WEATHERLINK", False),
        "read_dsn": src.get("OBS_DB_READ_URL") or src.get("OBS_TEST_DSN"),
        "write_dsn": src.get("OBS_DB_WRITE_URL") or src.get("OBS_TEST_DSN"),
        "migrate_dsn": src.get("OBS_DB_MIGRATE_URL") or src.get("OBS_TEST_DSN"),
        "rate_limit_per_minute": int(src.get("OBS_RATE_LIMIT_PER_MIN", "120")),
    }


def guard_fixture_isolation(
    *,
    fixture_mode: bool,
    env_mode: str,
    dsn: str | None = None,
    out_path: Path | None = None,
    production_db_names: tuple[str, ...] = ("production", "obs_production", "observations_prod"),
) -> None:
    """Enforce strict isolation so fixture/staging runs can never write production DBs or release/Pages artifacts."""
    if not fixture_mode:
        return
    if env_mode == "production":
        raise PermissionError("Fixture mode is forbidden when OBS_ENV=production")
    if dsn:
        parsed = urlsplit(dsn)
        db_name = parsed.path.lstrip("/").lower()
        if db_name in production_db_names or "prod" in db_name:
            raise PermissionError(f"Fixture mode refused production-named database {db_name!r}")
    if out_path is not None:
        resolved = out_path.resolve()
        for protected in PROTECTED_REPO_DIRS:
            p_res = protected.resolve()
            if resolved == p_res or p_res in resolved.parents:
                raise PermissionError(f"Fixture mode refused writing protected catalog path {out_path}")


@dataclass
class RuntimeStack:
    config: dict[str, Any]
    store: Any
    api: ObservationAPI

    def rebuild_api(
        self,
        *,
        approve_synthetic_routes: bool = False,
        enable_usgs: bool | None = None,
        enable_weatherlink: bool | None = None,
    ) -> ObservationAPI:
        en_usgs = self.config["enable_usgs"] if enable_usgs is None else enable_usgs
        en_wl = self.config["enable_weatherlink"] if enable_weatherlink is None else enable_weatherlink
        allow_syn = bool(self.config["fixture_mode"] or self.config["env_mode"] != "production")

        if approve_synthetic_routes:
            if not allow_syn or self.config["env_mode"] == "production":
                raise PermissionError("Synthetic route approval rejected in production mode")
            self.api = _build_synthetic_approved_api(
                self.store,
                enable_usgs=en_usgs,
                enable_weatherlink=en_wl,
                rate_limit_per_minute=self.config["rate_limit_per_minute"],
            )
        else:
            self.api = build_default_api(
                self.store,
                allow_synthetic=allow_syn,
                enable_usgs=en_usgs,
                enable_weatherlink=en_wl,
                rate_limiter=RateLimiter(max_requests=self.config["rate_limit_per_minute"], window_seconds=60),
            )
        return self.api

    def rollback_api_to_candidate(self) -> ObservationAPI:
        """Roll back API exposure to metadata-only candidate mode without modifying or erasing stored DB rows."""
        return self.rebuild_api(approve_synthetic_routes=False)

    def evaluate_health(
        self,
        *,
        now_dt: datetime | None = None,
        output_path: Path | None = None,
        enabled_overrides: dict[str, bool] | None = None,
    ) -> dict[str, Any]:
        if output_path is not None:
            guard_fixture_isolation(
                fixture_mode=self.config["fixture_mode"],
                env_mode=self.config["env_mode"],
                out_path=output_path,
            )
        overrides = (
            enabled_overrides
            if enabled_overrides is not None
            else {
                "water.observed-usgs-macmillan": bool(self.config["enable_usgs"]),
                "weather.observed-harbor": bool(self.config["enable_weatherlink"]),
            }
        )
        return evaluate_observation_suite(
            store=self.store,
            now_dt=now_dt or datetime.now(timezone.utc),
            enabled_overrides=overrides,
            output_path=output_path,
            is_preview=bool(self.config["fixture_mode"] or self.config["env_mode"] != "production"),
            is_simulation=False,
        )

    def close(self) -> None:
        close_fn = getattr(self.store, "close", None)
        if callable(close_fn):
            close_fn()


def _build_synthetic_approved_api(
    store: Any,
    *,
    enable_usgs: bool,
    enable_weatherlink: bool,
    rate_limit_per_minute: int = 120,
) -> ObservationAPI:
    api = ObservationAPI(
        store=store,
        allow_synthetic=True,
        rate_limiter=RateLimiter(max_requests=rate_limit_per_minute, window_seconds=60),
    )
    if enable_usgs:
        usgs_fields = ("gage_height_ft_navd88", "approval_status", "qualifier")
        usgs_policies = [
            DatasetPolicy("water.station-usgs-macmillan", "2026-12-15.1-fixture", "usgs-macmillan", "station", "approved", "public", usgs_fields),
            DatasetPolicy("water.observed-usgs-macmillan", "2026-12-15.1-fixture", "usgs-macmillan", "observed", "approved", "public", usgs_fields, max_age_seconds=USGS_MAX_AGE_SECONDS, cadence_seconds=360),
            DatasetPolicy("water.history-usgs-macmillan", "2026-12-15.1-fixture", "usgs-macmillan", "history", "approved", "public", usgs_fields, cadence_seconds=360),
            DatasetPolicy("water.summary-usgs-macmillan", "2026-12-15.1-fixture", "usgs-macmillan", "summary", "approved", "public", ("max_ft_navd88", "min_ft_navd88", "observed_range_ft")),
        ]
        meta = default_usgs_station_meta(
            edition="2026-12-15.1-fixture",
            status="approved",
            access="public",
            synthetic=True,
            dataset_links={
                "self": "/v1/environment/stations/usgs-macmillan",
                "latest": "/v1/environment/stations/usgs-macmillan/latest",
                "history": "/v1/environment/stations/usgs-macmillan/history",
                "summaries": "/v1/environment/stations/usgs-macmillan/summaries",
                "exports": "/v1/environment/stations/usgs-macmillan/exports",
                "catalog_record": "products/water/records/water.station-usgs-macmillan/2026-12-15.1.json",
            },
        )
        adapter = StoreProviderAdapter(
            store,
            station_meta=meta,
            dataset_policies={p.dataset_id: p for p in usgs_policies},
            allow_synthetic=True,
            expected_step_seconds=360,
        )
        api.register_provider(
            meta,
            adapter=adapter,
            policies=usgs_policies,
            role_map={
                "latest": "water.observed-usgs-macmillan",
                "history": "water.history-usgs-macmillan",
                "summaries": "water.summary-usgs-macmillan",
                "exports": "water.history-usgs-macmillan",
            },
        )
    if enable_weatherlink:
        wl_fields = ("wind_speed_kt", "wind_gust_kt", "wind_from_deg_true", "temp_f", "rh_pct", "bar_sea_level_inhg", "rain_in")
        wl_policies = [
            DatasetPolicy("weather.station-harbor", "2026-12-15.1-fixture", "harbor-weather", "station", "approved", "public", wl_fields),
            DatasetPolicy("weather.observed-harbor", "2026-12-15.1-fixture", "harbor-weather", "observed", "approved", "public", wl_fields, max_age_seconds=900, cadence_seconds=300),
            DatasetPolicy("weather.history-harbor", "2026-12-15.1-fixture", "harbor-weather", "history", "approved", "public", wl_fields, cadence_seconds=300),
            DatasetPolicy("weather.summary-harbor", "2026-12-15.1-fixture", "harbor-weather", "summary", "approved", "public", ("wind_speed_mean_kt", "rain_total_in")),
        ]
        wl_meta = {
            "version": 1,
            "station": "harbor-weather",
            "title": "Provincetown Harbor Weather Station (Isolated Fixture)",
            "provider": "Town of Provincetown via Davis WeatherLink",
            "steward": "Town of Provincetown Harbormaster",
            "dataset": "weather.station-harbor",
            "edition": "2026-12-15.1-fixture",
            "access": "public",
            "status": "approved",
            "synthetic": True,
            "location": {"crs": "EPSG:4326", "latitude": 42.0497, "longitude": -70.1822, "place": "MacMillan Pier (Fixture)"},
            "vertical_datum": None,
            "sensors": [
                {
                    "sensor": "outdoor",
                    "measures": ["wind_speed_kt", "temp_f", "rh_pct", "rain_in"],
                    "units": {"wind_speed_kt": "kn", "temp_f": "degF", "rh_pct": "percent", "rain_in": "in"},
                    "cadence_seconds": 300,
                    "max_age_seconds": 900,
                    "permitted_fields": ["wind_speed_kt", "wind_gust_kt", "wind_from_deg_true", "temp_f", "rh_pct", "rain_in"],
                },
                {
                    "sensor": "barometer",
                    "measures": ["bar_sea_level_inhg"],
                    "units": {"bar_sea_level_inhg": "inHg"},
                    "cadence_seconds": 300,
                    "max_age_seconds": 900,
                    "permitted_fields": ["bar_sea_level_inhg"],
                },
            ],
            "links": {
                "self": "/v1/environment/stations/harbor-weather",
                "latest": "/v1/environment/stations/harbor-weather/latest",
                "history": "/v1/environment/stations/harbor-weather/history",
                "summaries": "/v1/environment/stations/harbor-weather/summaries",
                "exports": "/v1/environment/stations/harbor-weather/exports",
                "catalog_record": "products/weather/records/weather.station-harbor/2026-12-15.1.json",
            },
            "attribution": "Town of Provincetown via Davis WeatherLink",
            "limitations": ["Labeled synthetic isolated Railway integration fixture."],
        }
        adapter = StoreProviderAdapter(
            store,
            station_meta=wl_meta,
            dataset_policies={p.dataset_id: p for p in wl_policies},
            allow_synthetic=True,
            expected_step_seconds=300,
        )
        api.register_provider(
            wl_meta,
            adapter=adapter,
            policies=wl_policies,
            role_map={
                "latest": "weather.observed-harbor",
                "history": "weather.history-harbor",
                "summaries": "weather.summary-harbor",
                "exports": "weather.history-harbor",
            },
        )
    return api


def build_runtime_stack(
    *,
    store: Any = None,
    dsn: str | None = None,
    env: dict[str, str] | None = None,
    approve_synthetic_routes: bool = False,
) -> RuntimeStack:
    cfg = parse_runtime_config(env)
    target_dsn = dsn or cfg["write_dsn"] or cfg["read_dsn"]
    guard_fixture_isolation(
        fixture_mode=cfg["fixture_mode"],
        env_mode=cfg["env_mode"],
        dsn=target_dsn,
    )
    store_mode = "live" if cfg["env_mode"] == "production" and not cfg["fixture_mode"] else "test"
    if store is None:
        if target_dsn:
            from observations.storage.pg_store import PostgresObservationStore

            store = PostgresObservationStore(target_dsn, mode=store_mode)
        else:
            store = MemoryObservationArchiveStore(mode=store_mode)
    stack = RuntimeStack(config=cfg, store=store, api=ObservationAPI(store=store))
    stack.rebuild_api(approve_synthetic_routes=approve_synthetic_routes)
    return stack
