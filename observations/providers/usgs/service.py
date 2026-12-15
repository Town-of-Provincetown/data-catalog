"""USGS MacMillan Pier approved V4 service wiring, policy enforcement, and release helpers (#152)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from observations.api.app import ObservationAPI
from observations.api.handlers import DatasetPolicy
from observations.providers.usgs.current import (
    USGS_CURRENT_DATASET,
    USGS_MAX_AGE_SECONDS,
    USGS_STATION_SLUG,
    register_usgs_api_station,
)
from observations.providers.usgs.history import USGS_DATASET_HISTORY
from observations.providers.usgs.summaries import USGS_SUMMARY_DATASET

REPO_ROOT = Path(__file__).resolve().parents[3]
USGS_SUPPLEMENT_PATH = REPO_ROOT / "releases" / "supplements" / "v4-usgs-macmillan" / "2026-12-15.1.json"

USGS_PUBLIC_FIELDS = (
    "observed_at",
    "retrieved_at",
    "provider_revised_at",
    "expires_at",
    "interval_s",
    "gage_height_ft_navd88",
    "unit",
    "vertical_datum",
    "approval_status",
    "qualifier",
    "quality",
    "revision_id",
    "withdrawn",
    "stale",
    "attribution",
)


def build_usgs_service_api(
    store: Any,
    *,
    service_edition: str = "2026-12-15.2",
    summary_edition: str = "2026-12-15.1",
    include_pending_weatherlink: bool = True,
    include_restricted_probe: bool = False,
) -> ObservationAPI:
    """Compose read-only ObservationAPI exposing approved USGS MacMillan endpoints while gating unapproved feeds."""
    api = ObservationAPI(store=store, allow_synthetic=(getattr(store, "mode", "live") == "test"))

    extra_policies = [
        DatasetPolicy(
            dataset_id=USGS_DATASET_HISTORY,
            edition=service_edition,
            station=USGS_STATION_SLUG,
            kind="history",
            status="approved",
            access="public",
            allowed_fields=USGS_PUBLIC_FIELDS,
            cadence_seconds=360,
            parent_edition=service_edition,
        ),
        DatasetPolicy(
            dataset_id=USGS_SUMMARY_DATASET,
            edition=summary_edition,
            station=USGS_STATION_SLUG,
            kind="summary",
            status="approved",
            access="public",
            allowed_fields=(
                "max_ft_navd88",
                "max_observed_at_utc",
                "max_ties_utc",
                "min_ft_navd88",
                "min_observed_at_utc",
                "min_ties_utc",
                "observed_range_ft",
            ),
            parent_edition=service_edition,
        ),
    ]
    if include_restricted_probe:
        extra_policies.append(
            DatasetPolicy(
                dataset_id="water.internal-usgs-diagnostics",
                edition=service_edition,
                station=USGS_STATION_SLUG,
                kind="observed",
                status="excluded",
                access="restricted",
                allowed_fields=("dsn", "token"),
            )
        )

    register_usgs_api_station(
        api,
        store,
        edition=service_edition,
        status="approved",
        access="public",
        extra_policies=extra_policies,
        extra_role_map={
            "history": USGS_DATASET_HISTORY,
            "summaries": USGS_SUMMARY_DATASET,
            "exports": USGS_DATASET_HISTORY,
        },
    )

    if include_pending_weatherlink:
        from observations.api.handlers import StoreProviderAdapter

        wl_meta = {
            "version": 1,
            "station": "harbor-weather",
            "title": "Provincetown Harbor Weather Station",
            "provider": "Town of Provincetown via Davis WeatherLink",
            "steward": "Town of Provincetown Harbormaster",
            "dataset": "weather.station-harbor",
            "edition": "2026-12-15.1",
            "access": "public",
            "status": "candidate",
            "synthetic": False,
            "location": {
                "crs": "EPSG:4326",
                "latitude": 42.0497,
                "longitude": -70.1822,
                "place": "MacMillan Pier, subject to confirming the installation",
            },
            "vertical_datum": None,
            "sensors": [
                {
                    "sensor": "outdoor",
                    "measures": ["wind_speed_kt", "temp_f"],
                    "units": {"wind_speed_kt": "kn", "temp_f": "degF"},
                    "cadence_seconds": 300,
                    "max_age_seconds": 900,
                    "permitted_fields": ["wind_speed_kt", "temp_f"],
                }
            ],
            "links": {
                "self": "/v1/environment/stations/harbor-weather",
                "latest": None,
                "history": None,
                "summaries": None,
                "exports": None,
                "catalog_record": "products/weather/records/weather.station-harbor/2026-12-15.1.json",
            },
            "attribution": "Town of Provincetown via Davis WeatherLink",
            "limitations": ["Metadata-only candidate edition pending Davis API credentials and #135 release."],
        }
        wl_policies = [
            DatasetPolicy("weather.station-harbor", "2026-12-15.1", "harbor-weather", "station", "candidate", "public", ("wind_speed_kt", "temp_f")),
            DatasetPolicy("weather.observed-harbor", "2026-12-15.1", "harbor-weather", "observed", "candidate", "public", ("wind_speed_kt", "temp_f"), max_age_seconds=900, cadence_seconds=300),
            DatasetPolicy("weather.history-harbor", "2026-12-15.1", "harbor-weather", "history", "candidate", "public", ("wind_speed_kt", "temp_f"), cadence_seconds=300),
            DatasetPolicy("weather.summary-harbor", "2026-12-15.1", "harbor-weather", "summary", "candidate", "public", ("wind_speed_mean_kt",)),
        ]
        wl_adapter = StoreProviderAdapter(
            store,
            station_meta=wl_meta,
            dataset_policies={p.dataset_id: p for p in wl_policies},
            allow_synthetic=False,
        )
        api.register_provider(
            wl_meta,
            adapter=wl_adapter,
            policies=wl_policies,
            role_map={
                "latest": "weather.observed-harbor",
                "history": "weather.history-harbor",
                "summaries": "weather.summary-harbor",
                "exports": "weather.history-harbor",
            },
        )
    return api


def load_usgs_supplement_manifest(path: Path = USGS_SUPPLEMENT_PATH) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))
