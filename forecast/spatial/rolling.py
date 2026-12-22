"""Stage content-addressed spatial packs locally from an approved browser tree."""
import argparse
from datetime import datetime, timezone
import fcntl
from hashlib import sha256
import json
from pathlib import Path
import re
from tempfile import TemporaryDirectory

from forecast.regions import REGION_ORDER, REGIONS, build_region_grid
from forecast.snapshot import read
from forecast.spatial.builder import LAYER_CONFIG, build_layer_pack
from forecast.spatial.sampler import is_outside_model_coverage
from forecast.spatial.validator import validate_spatial_bundle, verify_checksum
from forecast.timegrid import parse_utc
from scripts.release_catalog import check


# Browser field contracts. Pressure trend is categorical, without numeric units.
UNITS = {
    "wind": {"u10_ms": "m/s", "v10_ms": "m/s", "wind_speed_kt": "kn", "wind_gust_kt": "kn",
             "wind_from_deg": "deg_true", "wind_toward_deg": "deg_true"},
    "waves": {"wave_height_m": "m", "wave_height_ft": "ft", "wave_period_s": "s",
              "wave_from_deg": "deg_true", "wave_toward_deg": "deg_true",
              "wind_wave_height_ft": "ft", "wind_wave_period_s": "s", "wind_wave_from_deg": "deg_true",
              "swell_height_ft": "ft", "swell_period_s": "s", "swell_from_deg": "deg_true"},
    "pressure": {"mslp_hpa": "hPa", "mslp_inhg": "inHg", "delta_3h_hpa": "hPa/3h",
                 "delta_3h_inhg": "inHg/3h"},
}


def encode(obj):
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def validate_view(layer, model, region, view, source, units):
    lons, lats = build_region_grid(region)
    coverage = source["coverage"]
    grid = source["grid"]
    fields = set(units) | ({"trend"} if layer == "pressure" else set())
    if (source["region"] != region or grid["crs"] != "EPSG:4326"
            or (grid["longitudes"], grid["latitudes"]) != (lons, lats)
            or coverage["region_bbox_wgs84"] != list(REGIONS[region].bbox_wgs84)
            or coverage["point_count"] != len(lons) * len(lats)
            or units != UNITS[layer] or source["units"] != units or set(source["fields"]) != fields
            or set(source["data"]) != fields
            or any(view[key] != source[key] for key in ("fields", "coverage", "grid", "data", "stations"))):
        raise ValueError(f"Grid, units or source mismatch: {model}/{region}")
    data = source["data"]
    if layer == "pressure" and source["conventions"]["pressure_type"] != "mean_sea_level_pressure":
        raise ValueError("Surface pressure cannot replace MSLP")
    if layer in ("waves", "wind"):
        prefix = "wave" if layer == "waves" else "wind"
        a, b = prefix + "_from_deg", prefix + "_toward_deg"
        if (units[a] != "deg_true" or units[b] != "deg_true"
                or (layer == "wind" and source["conventions"]["direction_convention"] != "meteorological_from_deg_true")
                or (layer == "waves" and source["conventions"]["bearing_convention"] != "meteorological_from_true_north")):
            raise ValueError("Unexpected direction convention")
        for start, end in zip(data[a], data[b], strict=True):
            for x, y in zip(start, end, strict=True):
                if ((x is None) != (y is None)
                        or x is not None and (not 0 <= x <= 360 or not 0 <= y <= 360
                                             or abs((x - y) % 360 - 180) > 0.01)):
                    raise ValueError("Invalid travel direction")
    if model == "hrrr":
        for i, lat in enumerate(lats):
            for j, lon in enumerate(lons):
                if is_outside_model_coverage(model, lon, lat):
                    if any(row[i * len(lons) + j] is not None for key in units for row in data[key]):
                        raise ValueError("Non-null data beyond HRRR coverage")


def build(root, folder, now):
    """Read a fixed browser checkout. Recheck every subset against the signed-off inputs."""
    browser = root / "browser"
    check(browser, now=now)
    fc = browser / "data/forecasts"
    raw = (fc / "index.json").read_bytes()
    index = json.loads(raw)
    entries = index["datasets"]
    expected = {f"forecast.{k}.{m}" for k, cfg in LAYER_CONFIG.items() for m in cfg["models"]}
    if set(entries) != expected:
        raise ValueError("Wrong dataset set")
    runs = {key: entry["current_run"] for key, entry in entries.items()}
    for model in LAYER_CONFIG["wind"]["models"]:
        if runs[f"forecast.wind.{model}"] != runs[f"forecast.pressure.{model}"]:
            raise ValueError("Unpaired wind and pressure cycles")
    digest = sha256(raw).hexdigest()
    edition = index["generated_at"][:10] + "." + str(int(digest[:16], 16))
    assets, packs = [], {}
    for layer, cfg in LAYER_CONFIG.items():
        pack = build_layer_pack(layer, edition=edition, catalog_root=root)
        for model, item in pack["models"].items():
            key = f"forecast.{layer}.{model}"
            entry = entries[key]
            path = fc / entry["manifest_path"]
            manifest = read(path)
            if (item["dataset"] != key or entry["dataset"] != key or item["run_id"] != runs[key]
                    or manifest["layer"] != layer or manifest["model_id"] != model
                    or set(manifest["subsets"]) != set(REGION_ORDER)
                    or parse_utc(item["run_time"]).strftime("%Y%m%dT%H%MZ") != runs[key]
                    or parse_utc(item["issued_at"]) > now or parse_utc(item["run_time"]) > now
                    or any(item[k] != entry[k] for k in ("issued_at", "run_time", "expires_at"))
                    or manifest["units"] != pack["units"]):
                raise ValueError(f"Mixed cycle or units: {key}")
            for region in REGION_ORDER:
                meta = manifest["subsets"][region]
                if meta["path"] != f"{layer}/{region}.json":
                    raise ValueError("Unexpected regional path")
                subset = (path.parent / meta["path"]).read_bytes()
                verify_checksum(subset, meta["sha256"])
                source = json.loads(subset)
                if (source["coverage"]["status"] != meta["status"]
                        or any(source[k] != item[k] for k in ("issued_at", "expires_at", "conventions"))):
                    raise ValueError("Regional metadata mismatch")
                validate_view(layer, model, region, item["views"][region], source, pack["units"])
        body = encode(pack)
        (folder / cfg["filename"]).write_bytes(body)
        assets.append({"id": cfg["asset_id"], "path": cfg["filename"], "sha256": sha256(body).hexdigest()})
        packs[cfg["asset_id"]] = pack
    validate_spatial_bundle(packs, now_utc=now, enforce_freshness=True)
    doc = {"schema_version": 1, "edition": edition, "index_sha256": digest, "runs": runs, "assets": assets}
    (folder / "manifest.json").write_bytes(encode(doc))
    return doc


def verify_edition(folder, digest):
    raw = (folder / "manifest.json").read_bytes()
    verify_checksum(raw, digest)
    doc = json.loads(raw)
    if doc["schema_version"] != 1:
        raise ValueError("Unsupported spatial manifest")
    expected = {cfg["asset_id"]: layer for layer, cfg in LAYER_CONFIG.items()}
    runs = {}
    for asset in doc["assets"]:
        layer = expected.pop(asset["id"], None)
        if layer is None or asset["path"] != LAYER_CONFIG[layer]["filename"]:
            raise ValueError("Unexpected pack path")
        body = (folder / asset["path"]).read_bytes()
        verify_checksum(body, asset["sha256"])
        pack = json.loads(body)
        if (pack["edition"] != doc["edition"] or pack["asset_id"] != asset["id"]
                or pack["synthetic"] is not False or pack["data_kind"] != "forecast"
                or pack["layer"] != layer or pack["units"] != UNITS[layer]
                or set(pack["models"]) != set(LAYER_CONFIG[layer]["models"])):
            raise ValueError("Pack metadata mismatch")
        for model, item in pack["models"].items():
            key = f"forecast.{layer}.{model}"
            if (item["dataset"] != key or item["model_id"] != model
                    or parse_utc(item["run_time"]).strftime("%Y%m%dT%H%MZ") != item["run_id"]
                    or set(item["views"]) != set(REGION_ORDER)):
                raise ValueError("Pack model mismatch")
            runs[key] = item["run_id"]
    if expected or runs != doc["runs"]:
        raise ValueError("Incomplete or mismatched pack set")
    for model in LAYER_CONFIG["wind"]["models"]:
        if runs[f"forecast.wind.{model}"] != runs[f"forecast.pressure.{model}"]:
            raise ValueError("Unpaired archived wind and pressure cycles")
    return doc


def stage(root, output, *, now=None):
    """Only update the pointer after immutable files and current source agree."""
    editions = output / "editions"
    editions.mkdir(parents=True, exist_ok=True)
    latest = output / "latest.json"
    with (output / ".lock").open("a") as lock, TemporaryDirectory(dir=output) as tmp:
        fcntl.flock(lock, fcntl.LOCK_EX)
        folder = Path(tmp) / "bundle"
        folder.mkdir()
        doc = build(root, folder, now or datetime.now(timezone.utc))
        digest = sha256(encode(doc)).hexdigest()
        prior = None
        if latest.exists():
            prior = read(latest)["sha256"]
            if not re.fullmatch("[a-f0-9]{64}", prior):
                raise ValueError("Invalid prior digest")
            old = verify_edition(editions / prior, prior)
            if any(old["runs"][key] > run for key, run in doc["runs"].items()):
                raise ValueError("Cycle regression")
        target = editions / digest
        if not target.exists():
            folder.rename(target)
        verify_edition(target, digest)
        verify_checksum((root / "browser/data/forecasts/index.json").read_bytes(), doc["index_sha256"])
        if prior != digest:
            pointer = Path(tmp) / "latest.json"
            pointer.write_bytes(encode({"schema_version": 1, "sha256": digest, "previous_sha256": prior}))
            pointer.replace(latest)
        return digest


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path, help="Checkout containing browser/data/forecasts")
    parser.add_argument("output", type=Path, help="Private local staging directory")
    args = parser.parse_args()
    print(stage(args.root, args.output))
