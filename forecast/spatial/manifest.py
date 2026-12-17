"""Build M1-valid hosted map manifests combining prior editions with V5.3 spatial weather."""

from __future__ import annotations

import copy
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from forecast.regions import REGIONS
from forecast.spatial.builder import LAYER_CONFIG
from maps.validate import validate_manifest

DEFAULT_RAILWAY_BASE_URL = "https://maps-delivery-production.up.railway.app"


def build_spatial_assets(
    build_result: dict[str, Any],
    *,
    edition: str = "2026-12-16.6",
    base_url: str = DEFAULT_RAILWAY_BASE_URL,
) -> list[dict[str, Any]]:
    """Build M1-valid numeric_grid JSON asset definitions for weather.wind-10m, waves, and mslp."""
    na_spec = REGIONS["north-atlantic"]
    w, s, e, n = na_spec.bbox_wgs84
    step = na_spec.step_deg
    width = int(round((e - w) / step)) + 1
    height = int(round((n - s) / step)) + 1

    assets: list[dict[str, Any]] = []
    packs = build_result["packs"]
    summaries = build_result["asset_summaries"]

    titles = {
        "wind": "North Atlantic to Provincetown Spatial Wind Grids (10 m)",
        "waves": "North Atlantic to Provincetown Spatial Wave Grids (Total Sea & Swell)",
        "pressure": "North Atlantic to Provincetown Spatial Mean Sea Level Pressure Grids",
    }
    descriptions = {
        "wind": "Time-indexed 10 m Earth-relative wind (u10/v10, sustained kt, gusts kt, direction) across HRRR, GFS, ECMWF IFS, and DWD ICON for 5 canonical views.",
        "waves": "Time-indexed wave height (m/ft), period, direction, and swell/wind-wave partitions across GFS-Wave, ECMWF WAM, and DWD GWAM with strict land masking.",
        "pressure": "Time-indexed mean sea level pressure (hPa/inHg) and same-run 3h tendency across HRRR, GFS, ECMWF IFS, and DWD ICON.",
    }

    for layer, cfg in LAYER_CONFIG.items():
        asset_id = cfg["asset_id"]
        pack = packs[asset_id]
        meta = summaries[asset_id]
        # Representative temporal bounds from primary global model run
        rep_model = next(iter(pack["models"].values()))
        temporal = {
            "run_time": rep_model["run_time"],
            "issued_at": rep_model["issued_at"],
            "expires_at": rep_model["expires_at"],
            "valid_from": rep_model["valid_times"][0],
            "valid_to": rep_model["valid_times"][-1],
            "native_step_seconds": rep_model["native_step_seconds"],
            "valid_times": rep_model["valid_times"],
        }
        entry: dict[str, Any] = {
            "id": asset_id,
            "edition": edition,
            "kind": "numeric_grid",
            "format": "json",
            "encoding": "json",
            "quantity": cfg["quantity"],
            "delivery_mode": "hosted",
            "data_kind": "forecast",
            "synthetic": False,
            "title": titles[layer],
            "description": descriptions[layer],
            "url": f"{base_url.rstrip('/')}/v1/maps/editions/{asset_id}/{edition}/{cfg['filename']}",
            "sha256": meta["sha256"],
            "size_bytes": meta["size_bytes"],
            "bounds": [w, s, e, n],
            "crs": "EPSG:4326",
            "grid": {
                "width": width,
                "height": height,
                "cell_size": step,
                "origin_x": w,
                "origin_y": n,
                "scale": 1.0,
                "offset": 0.0,
                "dtype": "float32",
                "byte_order": "none",
            },
            "units": cfg["units_short"],
            "nodata": None,
            "temporal": temporal,
            "resolution": {
                "description": "Multi-view subsets (0.02 deg Harbor, 0.10 deg Cape Cod Bay, 0.50 deg New England, 1.0 deg Northeast, 4.0 deg North Atlantic) preserving native model boundaries."
            },
            "rights": dict(pack["rights"]),
            "parents": list(meta["parents"]),
            "limitations": list(rep_model["limitations"]),
        }
        if "vertical_datum" in cfg:
            entry["vertical_datum"] = dict(cfg["vertical_datum"])
        assets.append(entry)
    return assets


def build_combined_manifest(
    base_manifest: dict[str, Any],
    new_assets: list[dict[str, Any]],
    *,
    edition: str = "2026-12-16.6",
    catalog_root: Path | str = ".",
    catalog_revision: str | None = None,
) -> dict[str, Any]:
    """Merge new/updated assets into base_manifest without dropping prior published assets."""
    out = copy.deepcopy(base_manifest)
    by_id: dict[str, dict[str, Any]] = {}
    order: list[str] = []
    for asset in out.get("assets", []):
        aid = asset["id"]
        by_id[aid] = asset
        order.append(aid)
    for asset in new_assets:
        aid = asset["id"]
        if aid not in by_id:
            order.append(aid)
        by_id[aid] = asset

    out["schema_version"] = 1
    out["edition"] = edition
    out["manifest_id"] = f"maps.provincetown.{edition}"
    out["published_at"] = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    out["title"] = f"Town of Provincetown Coastal Maps Manifest ({edition})"
    out["description"] = "Combined V5.1 basemaps, V5.2 local geography, and V5.3 spatial weather forecasts."
    out["status"] = "published"
    if catalog_revision:
        out["catalog_revision"] = catalog_revision
    out["assets"] = [by_id[aid] for aid in order]

    errs = validate_manifest(out, catalog_root=catalog_root)
    if errs:
        raise ValueError(f"Combined manifest failed M1 validation: {errs[:5]}")
    return out
