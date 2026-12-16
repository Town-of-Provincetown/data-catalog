"""Download Railway candidates for release review without changing the live site."""

import argparse
import json
import tempfile
from datetime import datetime, timezone
from pathlib import Path

from forecast.timegrid import parse_utc
from forecast.validator import validate_health_report, validate_subset

from .worker import Candidates, HEALTH, MONITOR, SNAPSHOT, read_json, restore


def download(store, destination: Path):
    destination = destination.resolve()
    if destination.is_relative_to(Path.cwd()) or destination.exists():
        raise ValueError("Choose a new directory outside the checkout")
    with tempfile.TemporaryDirectory(dir=destination.parent) as tmp:
        data = Path(tmp) / "data"
        root = data / "forecasts"
        data.mkdir()
        restore(store, root)
        if not store.etags[SNAPSHOT]:
            raise ValueError("Railway has no forecast snapshot yet")
        for key in (MONITOR, HEALTH):
            raw = store.read(key)
            if not raw:
                raise ValueError(f"Missing {key}")
            (data / key).write_bytes(raw)
        monitor = read_json(data / MONITOR)
        validate_health_report(monitor)
        if monitor["simulated_outage"]:
            raise ValueError("Outage drills are excluded from release review")
        health = read_json(data / HEALTH)
        now = datetime.now(timezone.utc)
        datasets = read_json(root / "index.json")["datasets"]
        expired = []
        for name, entry in datasets.items():
            if monitor["feeds"][name]["run_time"] != entry["run_time"]:
                raise ValueError("Wait for the monitor to check the latest forecast snapshot")
            if parse_utc(entry["expires_at"]) <= now:
                expired.append(name)
            manifest_path = root / entry["manifest_path"]
            manifest = read_json(manifest_path)
            for part in manifest["subsets"].values():
                validate_subset(read_json(manifest_path.parent / part["path"]), manifest)
        print(json.dumps({"forecast_datasets": len(datasets), "expired": expired,
                          "monitor_time": monitor["generated_at"], "monitor": monitor["summary"],
                          "source_check_time": health["generated_at"], "sources": health["summary"]}))
        data.rename(destination)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    download(Candidates(), args.out)
