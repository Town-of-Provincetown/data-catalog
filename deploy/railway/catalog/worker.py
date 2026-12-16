"""One private Railway job per invocation. Only the release owner publishes to Pages."""

import argparse
import hashlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import zipfile
from datetime import datetime, timezone
from pathlib import Path

from forecast.monitor import run_operational_monitor
from forecast.timegrid import parse_utc
from forecast.validator import (
    validate_catalog_index, validate_health_report, validate_manifest, verify_run_checksums,
)
from scripts.health.check_sources import run_health_checks

BASE = Path("browser/data/forecasts")
SNAPSHOT = "forecasts.zip"
MONITOR = "operational-health.json"
HEALTH = "health.json"
JOBS = ("forecast-refresh", "forecast-monitor", "catalog-health")


class Candidates:
    """Each job owns a separate key. A stale invocation cannot replace a newer result."""

    def __init__(self):
        import boto3
        from botocore.config import Config

        self.bucket = os.environ["CATALOG_BUCKET"]
        self.client = boto3.client(
            "s3", endpoint_url=os.environ["AWS_ENDPOINT_URL_S3"],
            config=Config(s3={"addressing_style": "virtual"}, signature_version="s3v4",
                          request_checksum_calculation="when_required"),
        )
        self.etags = {}

    def read(self, key):
        try:
            response = self.client.get_object(Bucket=self.bucket, Key=key)
        except self.client.exceptions.NoSuchKey:
            self.etags[key] = None
            return None
        self.etags[key] = response["ETag"]
        data = response["Body"].read()
        if hashlib.sha256(data).hexdigest() != response["Metadata"]["sha256"]:
            raise ValueError(f"Digest mismatch for {key}")
        return data

    def write(self, key, data):
        previous = self.etags[key]
        condition = {"IfMatch": previous} if previous else {"IfNoneMatch": "*"}
        digest = hashlib.sha256(data).hexdigest()
        self.client.put_object(
            Bucket=self.bucket, Key=key, Body=data, Metadata={"sha256": digest},
            ContentType="application/zip" if key == SNAPSHOT else "application/json",
            **condition,
        )
        print(json.dumps({"saved": key, "sha256": digest, "bytes": len(data)}))


def read_json(path):
    return json.loads(path.read_bytes())


def verified_files(root):
    """Select only complete cycles reachable from the 11 known dataset pointers."""
    index = read_json(root / "index.json")
    validate_catalog_index(index)
    datasets = index["datasets"]
    if datasets.keys() != read_json(BASE / "index.json")["datasets"].keys():
        raise ValueError("Unexpected forecast dataset list")
    yield root / "index.json"
    for name, entry in datasets.items():
        path = root / "latest" / f"{name}.json"
        pointer = read_json(path)
        run = entry["current_run"]
        if (pointer["dataset"] != name or pointer["current_run"] != run
                or entry["manifest_path"] != f"runs/{name}/{run}/manifest.json"
                or pointer["manifest_path"] != entry["manifest_path"]):
            raise ValueError(f"Inconsistent pointer for {name}")
        if name.startswith("forecast.wind."):
            pressure = datasets[name.replace(".wind.", ".pressure.")]
            if pressure["current_run"] != run:
                raise ValueError(f"Misaligned pressure cycle for {name}")
        yield path
        for cycle in [run, *(p["run_id"] for p in pointer["previous_runs"])]:
            if not re.fullmatch(r"\d{8}T\d{4}Z", cycle):
                raise ValueError("Invalid cycle ID")
            directory = root / "runs" / name / cycle
            checked = verify_run_checksums(directory)
            manifest = read_json(directory / "manifest.json")
            validate_manifest(manifest)
            if (manifest["dataset"] != name or manifest["run_id"] != cycle
                    or manifest["synthetic"] or manifest["data_kind"] != "forecast"
                    or set(checked) != {"manifest.json", *(x["path"] for x in manifest["subsets"].values())}):
                raise ValueError(f"Invalid cycle for {name}")
            yield directory / "checksums.sha256"
            for item in checked:
                yield directory / item


def pack(root):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for path in verified_files(root):
            archive.write(path, path.relative_to(root))
    return buffer.getvalue()


def restore(store, root):
    data = store.read(SNAPSHOT)
    if data is None:
        print("First cycle. Using the packaged forecast baseline.")
        shutil.copytree(BASE, root)
    else:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            if sum(i.file_size for i in archive.infolist()) > 128 * 1024 * 1024:
                raise ValueError("Oversized forecast snapshot")
            for name in archive.namelist():
                path = Path(name)
                if path.is_absolute() or ".." in path.parts or not name.endswith((".json", "/checksums.sha256")):
                    raise ValueError("Unsafe forecast snapshot member")
            archive.extractall(root)
    list(verified_files(root))


def available_cycles():
    from forecast.providers import dwd_gwam, dwd_icon, ecmwf_ifs, ecmwf_wam, noaa_gfs, noaa_gfswave, noaa_hrrr

    return {
        "gfs": noaa_gfs.find_latest_complete_run,
        "hrrr": noaa_hrrr.find_latest_complete_synoptic_run,
        "ecmwf-ifs": ecmwf_ifs.find_latest_complete_run,
        "dwd-icon": dwd_icon.find_latest_complete_run,
        "gfswave": noaa_gfswave.find_latest_complete_run,
        "ecmwf-wam": ecmwf_wam.find_latest_complete_run,
        "dwd-gwam": dwd_gwam.find_latest_complete_run,
    }


def refresh(store, root):
    # A failed wind/pressure pair must leave both previous datasets intact.
    previous = read_json(root / "index.json")["datasets"]
    updated, failed = [], []
    for model, find_cycle in available_cycles().items():
        names = [k for k, entry in previous.items() if entry["model_id"] == model]
        try:
            latest = find_cycle()
            if all(latest <= parse_utc(previous[k]["run_time"]) for k in names):
                print(f"{model} has no newer complete cycle")
                continue
            with tempfile.TemporaryDirectory(dir=root.parent) as temp:
                candidate = shutil.copytree(root, Path(temp) / "candidate")
                subprocess.run(
                    [sys.executable, "-B", "-m", "forecast.cli", "refresh",
                     "--model", model, "--forecasts-root", str(candidate)],
                    check=True, timeout=900,
                )
                new = read_json(candidate / "index.json")["datasets"]
                for name in names:
                    if (parse_utc(new[name]["run_time"]) != latest
                            or parse_utc(new[name]["expires_at"]) <= datetime.now(timezone.utc)):
                        raise ValueError(f"Expired or unexpected cycle for {name}")
                root.rename(Path(temp) / "prior")
                candidate.rename(root)
                updated.append(model)
        except Exception as exc:
            failed.append(model)
            print(f"{model} retained its previous cycle ({type(exc).__name__})", file=sys.stderr)
    if updated:
        store.write(SNAPSHOT, pack(root))
    print(json.dumps({"updated": updated, "failed": failed}))
    if failed:
        raise RuntimeError("Some providers failed. Check the retained cycles in the health report.")


def run(job, store, directory):
    root = directory / "forecasts"
    if job in ("forecast-refresh", "forecast-monitor"):
        restore(store, root)
    if job == "forecast-refresh":
        refresh(store, root)
        return
    operational = store.read(MONITOR)
    if operational:
        validate_health_report(json.loads(operational))
        (directory / MONITOR).write_bytes(operational)
    if job == "forecast-monitor":
        key = MONITOR
        report = run_operational_monitor(forecasts_root=root, output_path=directory / key)
    elif job == "catalog-health":
        key = HEALTH
        previous = store.read(key)
        if previous:
            (directory / key).write_bytes(previous)
        report = run_health_checks(
            Path("releases/v1/index.json"), matrix_path=Path("migrations/v2/baseline/matrix.json"),
            output_path=directory / key, operational_health_path=directory / MONITOR,
        )
    else:
        raise ValueError("Unknown catalog job")
    print(json.dumps({"job": job, "generated_at": report["generated_at"], **report["summary"]}))
    store.write(key, (directory / key).read_bytes())


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("job", choices=JOBS)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as tmp:
        run(args.job, Candidates(), Path(tmp))
