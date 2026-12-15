"""Preserve published forecast cycles between independent Pages builds."""
import json
from pathlib import Path
import shutil
import subprocess
import tempfile

from .validator import (validate_catalog_index, validate_health_report, validate_manifest,
                        validate_subset, verify_run_checksums)


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def verify(root):
    index = read(root / "index.json")
    validate_catalog_index(index)
    expected = {p.stem for p in (root / "latest").glob("*.json")}
    if not expected or expected != set(index["datasets"]):
        raise ValueError("Incomplete forecast snapshot")
    for dataset, entry in index["datasets"].items():
        pointer = read(root / "latest" / f"{dataset}.json")
        run = entry["current_run"]
        folder = root / "runs" / dataset / run
        if (pointer["current_run"] != run or pointer["dataset"] != dataset or
                entry["manifest_path"] != f"runs/{dataset}/{run}/manifest.json" or
                pointer["manifest_path"] != entry["manifest_path"]):
            raise ValueError(f"Pointer mismatch for {dataset}")
        for past in pointer.get("previous_runs", []):
            verify_run_checksums(folder.parent / past["run_id"])
        verify_run_checksums(folder)
        manifest = read(folder / "manifest.json")
        validate_manifest(manifest)
        if manifest["run_id"] != run or manifest["dataset"] != dataset:
            raise ValueError(f"Manifest mismatch for {dataset}")
        for info in manifest["subsets"].values():
            validate_subset(read(folder / info["path"]), manifest)
    return expected


def stage(data, output):
    """Package only the verified current cycles and their bounded rollback history."""
    root = data / "forecasts"
    datasets = verify(root)
    validate_health_report(read(data / "operational-health.json"))
    target = output / "forecasts"
    shutil.copytree(root / "latest", target / "latest")
    shutil.copyfile(root / "index.json", target / "index.json")
    for dataset in datasets:
        pointer = read(root / "latest" / f"{dataset}.json")
        runs = {pointer["current_run"], *(item["run_id"] for item in pointer["previous_runs"])}
        for run in runs:
            rel = Path("runs") / dataset / run
            shutil.copytree(root / rel, target / rel)
    shutil.copyfile(data / "operational-health.json", output / "operational-health.json")


def restore(source, destination):
    incoming = source / "forecasts"
    if incoming.exists():
        if verify(incoming) != set(read(destination / "forecasts/index.json")["datasets"]):
            raise ValueError("Dataset list has changed. Rebuild the snapshot before publishing.")
        # Replace the directory, so a retired pointer cannot survive a rollback.
        with tempfile.TemporaryDirectory(dir=destination) as tmp:
            target = destination / "forecasts"
            target.rename(Path(tmp) / "old")
            try:
                shutil.copytree(incoming, target)
            except Exception:
                if target.exists():
                    shutil.rmtree(target)
                (Path(tmp) / "old").rename(target)
                raise
    health = source / "operational-health.json"
    if health.exists():
        validate_health_report(read(health))
        target = destination / health.name
        if not target.exists() or read(health)["generated_at"] > read(target)["generated_at"]:
            shutil.copyfile(health, target)


def download(workflow, artifact, destination):
    # Only restore artifacts produced by successful runs of this production workflow.
    listing = subprocess.check_output([
        "gh", "api", f"repos/{{owner}}/{{repo}}/actions/workflows/{workflow}/runs"
        "?branch=production&status=success&per_page=10",
    ])
    for run in json.loads(listing)["workflow_runs"]:
        if run["event"] not in ("schedule", "workflow_dispatch"):
            continue
        names = subprocess.check_output([
            "gh", "api", run["artifacts_url"], "--jq", ".artifacts[].name",
        ], text=True).splitlines()
        if artifact not in names:
            continue
        with tempfile.TemporaryDirectory() as tmp:
            subprocess.run(["gh", "run", "download", str(run["id"]), "-n", artifact, "-D", tmp], check=True)
            if not (Path(tmp) / "operational-health.json").is_file():
                raise ValueError("Missing health report")
            if workflow == "forecast-refresh.yml" and not (Path(tmp) / "forecasts/index.json").is_file():
                raise ValueError("Missing forecast snapshot")
            restore(Path(tmp), destination)
        print(f"Restored {artifact} from run {run['id']}")
        return
    print(f"No prior {artifact} available for initial deployment")


if __name__ == "__main__":
    import sys
    data = Path("browser/data")
    if len(sys.argv) == 2:
        stage(data, Path(sys.argv[1]))
        sys.exit(0)
    download("forecast-refresh.yml", "forecast-snapshot", data)
    download("forecast-monitor.yml", "published-forecast-health", data)
