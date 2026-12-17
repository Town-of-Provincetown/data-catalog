"""Audit of #119-#123 V3 model runs, licensing, endpoints, and non-extrapolation policy."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from forecast.regions import REGIONS, REGION_ORDER

ECMWF_PRIMARY_MIRROR = "https://storage.googleapis.com/ecmwf-open-data/"
ECMWF_FALLBACK_MIRROR = "https://ecmwf-forecasts.s3.eu-central-1.amazonaws.com/"
ECMWF_FORBIDDEN_PRIMARY = "https://data.ecmwf.int/forecasts/"

PROVIDER_ENDPOINTS: dict[str, dict[str, Any]] = {
    "ecmwf-ifs": {
        "primary": ECMWF_PRIMARY_MIRROR,
        "fallback": ECMWF_FALLBACK_MIRROR,
        "blocked_note": f"{ECMWF_FORBIDDEN_PRIMARY} returns HTTP 401; use GCP Open Data mirror (200/206, CORS *) primary with AWS S3 fallback.",
        "license": "CC-BY-4.0 (ECMWF Open Data)",
        "redistribution": "permitted",
    },
    "ecmwf-wam": {
        "primary": ECMWF_PRIMARY_MIRROR,
        "fallback": ECMWF_FALLBACK_MIRROR,
        "blocked_note": f"{ECMWF_FORBIDDEN_PRIMARY} returns HTTP 401; use GCP Open Data mirror primary with AWS S3 fallback.",
        "license": "CC-BY-4.0 (ECMWF Open Data)",
        "redistribution": "permitted",
    },
    "hrrr": {
        "primary": "https://noaa-hrrr-bdp-pds.s3.amazonaws.com/",
        "fallback": "https://nomads.ncep.noaa.gov/pub/data/nccf/com/hrrr/prod/",
        "license": "U.S. Government public domain (17 U.S.C. 105)",
        "redistribution": "permitted",
        "wind_rotation": "LCC grid-relative (u,v) rotated to Earth-relative (E,N) using rotcon=sin(38.5 deg), lon_xx=-97.5 deg",
        "domain_mask": "CONUS only (east of -60.92 deg W masked as null/outside_coverage)",
    },
    "gfs": {
        "primary": "https://noaa-gfs-bdp-pds.s3.amazonaws.com/",
        "fallback": "https://nomads.ncep.noaa.gov/pub/data/nccf/com/gfs/prod/",
        "license": "U.S. Government public domain (17 U.S.C. 105)",
        "redistribution": "permitted",
    },
    "gfswave": {
        "primary": "https://noaa-gfs-bdp-pds.s3.amazonaws.com/",
        "fallback": "https://nomads.ncep.noaa.gov/pub/data/nccf/com/gfs/prod/",
        "license": "U.S. Government public domain (17 U.S.C. 105)",
        "redistribution": "permitted",
    },
    "dwd-icon": {
        "primary": "https://opendata.dwd.de/weather/nwp/icon/",
        "fallback": None,
        "license": "CC-BY-4.0 (DWD Open Data)",
        "redistribution": "permitted",
    },
    "dwd-gwam": {
        "primary": "https://opendata.dwd.de/weather/maritime/wave_models/gwam/",
        "fallback": None,
        "license": "CC-BY-4.0 (DWD Open Data)",
        "redistribution": "permitted",
    },
}

EXCLUDED_SOURCES: list[dict[str, str]] = [
    {
        "id": "wind.model",
        "provider": "Open-Meteo",
        "redistribution": "prohibited",
        "reason": "Non-commercial / redistribution prohibited in #122; excluded from hosted V5.3 spatial grids.",
    },
    {
        "id": "water.waves",
        "provider": "Open-Meteo",
        "redistribution": "prohibited",
        "reason": "Redistribution prohibited in #122; replaced by direct NOAA GFS-Wave, ECMWF WAM, and DWD GWAM GRIB2 subsets.",
    },
]


def run_source_audit(catalog_root: Path | str = ".") -> dict[str, Any]:
    """Audit #119-#123 V3 forecast datasets, runs, licensing, and spatial policies."""
    root = Path(catalog_root)
    forecasts_dir = root / "browser" / "data" / "forecasts"
    index_doc = json.loads((forecasts_dir / "index.json").read_text(encoding="utf-8"))
    datasets = index_doc.get("datasets", {})
    audited_runs: list[dict[str, Any]] = []
    for ds_id in sorted(datasets):
        meta = datasets[ds_id]
        run_id = meta["current_run"]
        mpath = forecasts_dir / meta["manifest_path"]
        manifest = json.loads(mpath.read_text(encoding="utf-8"))
        model_id = manifest["model_id"]
        ep = PROVIDER_ENDPOINTS.get(model_id, {})
        audited_runs.append(
            {
                "dataset": ds_id,
                "layer": manifest["layer"],
                "model_id": model_id,
                "run_id": run_id,
                "run_time": manifest["run_time"],
                "issued_at": manifest["issued_at"],
                "expires_at": manifest["expires_at"],
                "native_step_seconds": manifest["native_step_seconds"],
                "views": list(REGION_ORDER),
                "redistribution": ep.get("redistribution", "permitted"),
                "license": manifest.get("license") or ep.get("license"),
                "primary_endpoint": ep.get("primary"),
                "fallback_endpoint": ep.get("fallback"),
                "synthetic": manifest.get("synthetic", False),
            }
        )

    return {
        "schema_version": 1,
        "audit_scope": "#119-#123 V3 forecast runs, station products, licensing, and #206 spatial grid eligibility",
        "allow_station_to_grid_extrapolation": False,
        "preserve_missing_and_boundaries": True,
        "ecmwf_mirror_policy": {
            "primary": ECMWF_PRIMARY_MIRROR,
            "fallback": ECMWF_FALLBACK_MIRROR,
            "blocked_url": ECMWF_FORBIDDEN_PRIMARY,
            "reason": "Direct data.ecmwf.int returns HTTP 401; GCP Open Data mirror verified 200/206 with CORS *.",
        },
        "excluded_sources": EXCLUDED_SOURCES,
        "views": {r: REGIONS[r].to_dict() for r in REGION_ORDER},
        "audited_dataset_count": len(audited_runs),
        "audited_datasets": audited_runs,
    }
