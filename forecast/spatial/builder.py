"""Build deterministic spatial weather packs and bandwidth reports from V3 forecast runs."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

from forecast.regions import REGIONS, REGION_ORDER
from forecast.spatial.audit import ECMWF_PRIMARY_MIRROR, PROVIDER_ENDPOINTS, run_source_audit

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


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _load_v3_latest_runs(forecasts_dir: Path) -> dict[str, dict[str, Any]]:
    index_doc = json.loads((forecasts_dir / "index.json").read_text(encoding="utf-8"))
    out: dict[str, dict[str, Any]] = {}
    for ds_id, meta in index_doc.get("datasets", {}).items():
        run_id = meta["current_run"]
        mpath = forecasts_dir / meta["manifest_path"]
        out[ds_id] = json.loads(mpath.read_text(encoding="utf-8"))
        out[ds_id]["_run_dir"] = str((forecasts_dir / "runs" / ds_id / run_id).resolve())
    return out


def build_layer_pack(
    layer: str,
    *,
    edition: str = "2026-12-16.6",
    catalog_root: Path | str = ".",
) -> dict[str, Any]:
    """Assemble one time-indexed multi-model, multi-view spatial pack from V3 runs."""
    cfg = LAYER_CONFIG[layer]
    root = Path(catalog_root)
    forecasts_dir = root / "browser" / "data" / "forecasts"
    runs = _load_v3_latest_runs(forecasts_dir)

    models_out: dict[str, Any] = {}
    units_union: dict[str, str] = {}
    parents: list[dict[str, str]] = []

    for model_id in cfg["models"]:
        ds_id = f"{cfg['dataset_prefix']}.{model_id}"
        manifest = runs[ds_id]
        run_dir = Path(manifest["_run_dir"])
        parents.append(
            {
                "id": ds_id,
                "edition": str(manifest.get("provenance", {}).get("catalog_edition") or "2026-12-15.1"),
            }
        )
        views_out: dict[str, Any] = {}
        conventions: dict[str, Any] = {}
        limitations: list[str] = []
        for view_id in REGION_ORDER:
            vpath = run_dir / layer / f"{view_id}.json"
            vdoc = json.loads(vpath.read_text(encoding="utf-8"))
            if not units_union:
                units_union.update(vdoc.get("units", {}))
            if not conventions:
                conventions = dict(vdoc.get("conventions", {}))
            if not limitations:
                limitations = list(vdoc.get("limitations", []))
            views_out[view_id] = {
                "region": view_id,
                "bbox_wgs84": list(REGIONS[view_id].bbox_wgs84),
                "step_deg": REGIONS[view_id].step_deg,
                "grid": vdoc["grid"],
                "coverage": vdoc["coverage"],
                "fields": vdoc["fields"],
                "data": vdoc["data"],
                "stations": vdoc.get("stations", {}),
            }

        ep = PROVIDER_ENDPOINTS.get(model_id, {})
        models_out[model_id] = {
            "dataset": ds_id,
            "model_id": model_id,
            "model": manifest["model"],
            "provider": manifest["provider"],
            "run_id": manifest["run_id"],
            "run_time": manifest["run_time"],
            "issued_at": manifest["issued_at"],
            "retrieved_at": manifest["retrieved_at"],
            "expires_at": manifest["expires_at"],
            "native_step_seconds": manifest["native_step_seconds"],
            "valid_times": manifest["valid_times"],
            "conventions": conventions,
            "limitations": limitations,
            "endpoint_primary": ep.get("primary"),
            "endpoint_fallback": ep.get("fallback"),
            "views": views_out,
        }

    pack: dict[str, Any] = {
        "schema_version": 1,
        "asset_id": cfg["asset_id"],
        "edition": edition,
        "layer": layer,
        "quantity": cfg["quantity"],
        "data_kind": "forecast",
        "synthetic": False,
        "units": units_union,
        "models": models_out,
        "rights": {
            "access": "public",
            "redistribution": "permitted",
            "license": "U.S. Government Public Domain (NOAA) and CC-BY-4.0 (ECMWF Open Data, DWD Open Data)",
            "attribution": "NOAA NCEP, ECMWF Open Data (GCP Open Data mirror), DWD Open Data",
            "display_warning": "Guidance only — verify with official NWS marine forecasts and local observations.",
        },
        "provenance": {
            "reused_v3_datasets": [p["id"] for p in parents],
            "parents": parents,
            "ecmwf_primary_mirror": ECMWF_PRIMARY_MIRROR,
            "station_extrapolation_prohibited": True,
        },
    }
    if "vertical_datum" in cfg:
        pack["vertical_datum"] = dict(cfg["vertical_datum"])
    return pack


def build_spatial_artifacts(
    *,
    edition: str = "2026-12-16.6",
    catalog_root: Path | str = ".",
    pack_out_dir: Path | str | None = None,
    write_repo_artifacts: bool = True,
) -> dict[str, Any]:
    """Build all 3 spatial packs, measure per-view bandwidth, and write compact repo artifacts."""
    root = Path(catalog_root)
    artifacts_dir = root / "forecast" / "spatial" / "artifacts"
    if write_repo_artifacts:
        artifacts_dir.mkdir(parents=True, exist_ok=True)
    bundle_dir = Path(pack_out_dir) if pack_out_dir is not None else None
    if bundle_dir is not None:
        bundle_dir.mkdir(parents=True, exist_ok=True)

    packs: dict[str, dict[str, Any]] = {}
    asset_summaries: dict[str, Any] = {}
    view_bandwidth: dict[str, dict[str, Any]] = {
        v: {"raw_bytes": 0, "gzip_bytes": 0, "layers": {}} for v in REGION_ORDER
    }

    import gzip

    for layer, cfg in LAYER_CONFIG.items():
        pack = build_layer_pack(layer, edition=edition, catalog_root=root)
        raw_bytes = json.dumps(pack, separators=(",", ":"), sort_keys=True).encode("utf-8")
        gz_bytes = gzip.compress(raw_bytes, compresslevel=6)
        sha = _sha256_bytes(raw_bytes)
        packs[cfg["asset_id"]] = pack

        if bundle_dir is not None:
            (bundle_dir / cfg["filename"]).write_bytes(raw_bytes)

        for view_id in REGION_ORDER:
            view_slice = {
                m_id: m_doc["views"][view_id]
                for m_id, m_doc in pack["models"].items()
            }
            v_raw = json.dumps(view_slice, separators=(",", ":")).encode("utf-8")
            v_gz = gzip.compress(v_raw, compresslevel=6)
            view_bandwidth[view_id]["raw_bytes"] += len(v_raw)
            view_bandwidth[view_id]["gzip_bytes"] += len(v_gz)
            view_bandwidth[view_id]["layers"][layer] = {
                "raw_bytes": len(v_raw),
                "gzip_bytes": len(v_gz),
            }

        asset_summaries[cfg["asset_id"]] = {
            "asset_id": cfg["asset_id"],
            "edition": edition,
            "layer": layer,
            "filename": cfg["filename"],
            "sha256": sha,
            "size_bytes": len(raw_bytes),
            "gzip_bytes": len(gz_bytes),
            "models": sorted(pack["models"].keys()),
            "parents": pack["provenance"]["parents"],
        }

    total_raw = sum(a["size_bytes"] for a in asset_summaries.values())
    total_gz = sum(a["gzip_bytes"] for a in asset_summaries.values())
    audit_report = run_source_audit(root)
    bandwidth_report = {
        "schema_version": 1,
        "edition": edition,
        "total_hosted_raw_bytes": total_raw,
        "total_hosted_gzip_bytes": total_gz,
        "assets": asset_summaries,
        "views": view_bandwidth,
    }
    spatial_index = {
        "schema_version": 1,
        "edition": edition,
        "views": list(REGION_ORDER),
        "assets": asset_summaries,
        "v3_preserved": True,
        "allow_station_to_grid_extrapolation": False,
    }

    if write_repo_artifacts:
        (artifacts_dir / "audit-report.json").write_text(
            json.dumps(audit_report, indent=2) + "\n", encoding="utf-8"
        )
        (artifacts_dir / "spatial-index.json").write_text(
            json.dumps(spatial_index, indent=2) + "\n", encoding="utf-8"
        )
        bw_text = json.dumps(bandwidth_report, indent=2) + "\n"
        (artifacts_dir / "bandwidth-report.json").write_text(bw_text, encoding="utf-8")
        (root / "forecast" / "spatial" / "bandwidth-report.json").write_text(
            bw_text, encoding="utf-8"
        )

    return {
        "edition": edition,
        "packs": packs,
        "asset_summaries": asset_summaries,
        "bandwidth_report": bandwidth_report,
        "audit_report": audit_report,
    }


def load_spatial_bundle(bundle_dir: Path | str) -> dict[str, dict[str, Any]]:
    """Load the 3 built spatial JSON packs from disk."""
    base = Path(bundle_dir)
    out: dict[str, dict[str, Any]] = {}
    for cfg in LAYER_CONFIG.values():
        p = base / cfg["filename"]
        out[cfg["asset_id"]] = json.loads(p.read_text(encoding="utf-8"))
    return out
