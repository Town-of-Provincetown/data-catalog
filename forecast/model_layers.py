"""Shared model definitions for spatial builds and signed-out monitoring."""
from typing import Any

LAYER_CONFIG: dict[str, dict[str, Any]] = {
    "wind": {
        "asset_id": "weather.wind-10m",
        "filename": "weather-wind-10m.json",
        "quantity": "wind_10m",
        "units_short": "kt",
        "models": ("hrrr", "gfs", "ecmwf-ifs", "dwd-icon"),
        "dataset_prefix": "forecast.wind",
    },
    "waves": {
        "asset_id": "weather.waves",
        "filename": "weather-waves.json",
        "quantity": "wave_height",
        "units_short": "m",
        "models": ("gfswave", "ecmwf-wam", "dwd-gwam"),
        "dataset_prefix": "forecast.waves",
        "vertical_datum": {
            "datum": "MSL",
            "epoch": "instantaneous-sea-surface",
            "units": "m",
            "positive": "up",
            "uncertainty": "0.15 m model grid sampling uncertainty; harbor shelter unresolved",
        },
    },
    "pressure": {
        "asset_id": "weather.mslp",
        "filename": "weather-mslp.json",
        "quantity": "mean_sea_level_pressure",
        "units_short": "hPa",
        "models": ("hrrr", "gfs", "ecmwf-ifs", "dwd-icon"),
        "dataset_prefix": "forecast.pressure",
    },
}
