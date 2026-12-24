"""Select only the verified current model files from one approved Pages release."""
from hashlib import sha256
import json
from pathlib import Path
import re

from forecast.model_layers import LAYER_CONFIG
from forecast.regions import REGION_ORDER
from forecast.snapshot import _require_within, _verify_run_dir, read
from forecast.spatial.rolling import validate_view, verify_edition
from forecast.spatial.validator import validate_spatial_bundle
from forecast.timegrid import parse_utc
from forecast.validator import validate_catalog_index


def _rights(model, manifest):
    if model in ("hrrr", "gfs", "gfswave"):
        provider = "NOAA National Centers for Environmental Prediction (NCEP)"
        license_name = "U.S. Government public domain (17 U.S.C. 105)"
        mode = "permitted"
    elif model in ("ecmwf-ifs", "ecmwf-wam"):
        suffix = "ECMWF" if manifest["layer"] == "pressure" else "ECMWF Open Data"
        provider = f"European Centre for Medium-Range Weather Forecasts ({suffix})"
        license_name = "CC BY 4.0 (ECMWF Open Data)"
        mode = "permitted-with-attribution"
    elif model in ("dwd-icon", "dwd-gwam"):
        provider = "Deutscher Wetterdienst (DWD Open Data)"
        license_name = "CC BY 4.0 / GeoNutzV (DWD Open Data)"
        mode = "permitted-with-attribution"
    else:
        raise ValueError("Unreviewed history model")
    if (manifest["provider"] != provider or manifest["license"] != license_name
            or manifest["redistribution"] != mode or not manifest["attribution"].strip()):
        raise ValueError(f"Unreviewed model rights for {model}")


def collect(root: Path) -> tuple[dict, list[str]]:
    """Verify the historical edition at rest. Caller authenticates its release origin."""
    def path(name):
        return _require_within(root / name, root, "historical model")

    raw = path("index.json").read_bytes()
    index = json.loads(raw)
    validate_catalog_index(index)
    digest = sha256(raw).hexdigest()
    latest = read(path("spatial/latest.json"))
    sid = latest["sha256"]
    if latest["schema_version"] != 1 or not re.fullmatch("[a-f0-9]{64}", sid):
        raise ValueError("Invalid spatial pointer")
    folder = f"spatial/editions/{sid}"
    files = ["index.json", "spatial/latest.json", f"{folder}/manifest.json"]
    path(files[-1])
    for config in LAYER_CONFIG.values():
        name = f"{folder}/{config['filename']}"
        path(name)
        files.append(name)
    spatial = verify_edition(path(folder), sid)
    entries = index["datasets"]
    if (spatial["index_sha256"] != digest or set(entries) != set(spatial["runs"])
            or spatial["edition"] != index["generated_at"][:10] + "." + str(int(digest[:16], 16))):
        raise ValueError("Spatial and forecast indexes disagree")

    packs = {asset["id"]: read(path(f"{folder}/{asset['path']}")) for asset in spatial["assets"]}
    validate_spatial_bundle(packs)
    datasets, years = {}, set()
    for key, run in sorted(spatial["runs"].items()):
        _, layer, model = key.split(".")
        entry = entries[key]
        pack = packs[LAYER_CONFIG[layer]["asset_id"]]
        item = pack["models"][model]
        if run != parse_utc(item["run_time"]).strftime("%Y%m%dT%H%MZ"):
            raise ValueError("Unexpected run ID")
        prefix = f"runs/{key}/{run}"
        name = f"{prefix}/manifest.json"
        if entry["current_run"] != run or entry["manifest_path"] != name:
            raise ValueError("Forecast path or cycle mismatch")
        manifest = _verify_run_dir(path(prefix), key, run, validate_subsets=True)
        _rights(model, manifest)
        if (set(manifest["subsets"]) != set(REGION_ORDER)
                or manifest["units"] != pack["units"] or manifest["model_id"] != model
                or manifest["layer"] != layer or manifest["synthetic"] is not False
                or any(entry[k] != manifest[k] for k in (
                    "dataset", "model_id", "model", "layer", "provider", "synthetic",
                    "data_kind", "run_time", "issued_at", "expires_at"))
                or any(item[k] != manifest[k] for k in (
                    "provider", "model", "valid_times", "native_step_seconds", "run_time",
                    "issued_at", "expires_at", "retrieved_at"))):
            raise ValueError(f"Mixed model metadata for {key}")
        files.extend((name, f"{prefix}/checksums.sha256"))
        for region in REGION_ORDER:
            rel = f"{layer}/{region}.json"
            meta = manifest["subsets"][region]
            body = path(f"{prefix}/{rel}").read_bytes()
            if meta["path"] != rel or meta["sha256"] != sha256(body).hexdigest():
                raise ValueError("Regional file mismatch")
            subset = json.loads(body)
            if (subset["region"] != region or subset["coverage"]["status"] != meta["status"]
                    or subset["conventions"] != item["conventions"]
                    or any(subset[k] != manifest[k] for k in (
                        "issued_at", "expires_at", "provider", "license"))):
                raise ValueError("Regional metadata mismatch")
            validate_view(layer, model, region, item["views"][region], subset, pack["units"])
            files.append(f"{prefix}/{rel}")
        if model.startswith("ecmwf-"):
            years.add(manifest["run_time"][:4])
        datasets[key] = {k: manifest[k] for k in (
            "run_id", "run_time", "issued_at", "expires_at", "retrieved_at", "valid_from",
            "valid_to", "provider", "license", "attribution", "redistribution")}
        datasets[key]["manifest_path"] = name

    return {
        "edition": spatial["edition"], "spatial_sha256": sid, "index_sha256": digest,
        "generated_at": index["generated_at"], "assets": spatial["assets"], "datasets": datasets,
        "attribution": [
            "Town of Provincetown regional grid samples and unit conversions. Historical guidance only.",
            "NOAA NCEP GFS, GFS-Wave and HRRR. US public domain. No NOAA endorsement.",
            "Source: Deutscher Wetterdienst (DWD), ICON and GWAM. https://opendata.dwd.de/weather/nwp/",
            f"© {', '.join(sorted(years))} European Centre for Medium-Range Weather Forecasts (ECMWF). "
            "This service is based on ECMWF data and products. https://www.ecmwf.int/",
            "ECMWF and DWD data: CC BY 4.0 https://creativecommons.org/licenses/by/4.0/",
            "ECMWF accepts no liability for errors, omissions, availability or losses or damage from use. "
            "https://apps.ecmwf.int/datasets/licences/general/",
        ],
    }, sorted(files)
