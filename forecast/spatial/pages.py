"""Local rehearsal of a complete Pages capture, model release and recovery."""

from hashlib import sha256
import json
from pathlib import Path
import re
import shutil
from tempfile import TemporaryDirectory

from deploy.railway.catalog.worker import verified_files
from forecast.snapshot import read
from forecast.spatial.rolling import LAYER_CONFIG, stage, verify_edition
from scripts import pages_snapshot

FORECAST = Path("data/forecasts")
SPATIAL = FORECAST / "spatial"
PACKS = [cfg["filename"] for cfg in LAYER_CONFIG.values()]


def copy_editions(get, output, index):
    """Fetch only known filenames under current and previous content digests."""
    raw = get("latest.json")
    pointer = json.loads(raw)
    current = pointer["sha256"]
    previous = pointer["previous_sha256"]
    if pointer["schema_version"] != 1 or current == previous:
        raise ValueError("Invalid spatial pointer")
    for digest in [current] if previous is None else [current, previous]:
        if not isinstance(digest, str) or not re.fullmatch("[0-9a-f]{64}", digest):
            raise ValueError("Invalid spatial digest")
        relative = f"editions/{digest}"
        folder = output / relative
        folder.mkdir(parents=True)
        for name in ["manifest.json", *PACKS]:
            (folder / name).write_bytes(get(f"{relative}/{name}"))
        doc = verify_edition(folder, digest)
        if digest == current:
            expected = {k: v["current_run"] for k, v in json.loads(index)["datasets"].items()}
            if doc["index_sha256"] != sha256(index).hexdigest() or doc["runs"] != expected:
                raise ValueError("Spatial release does not match forecast index")
    if get("latest.json") != raw:
        raise ValueError("Spatial pointer changed during capture")
    (output / "latest.json").write_bytes(raw)


def capture(output):
    """Capture a spatial-enabled site. A missing or inconsistent pointer is fatal."""
    with TemporaryDirectory(dir=output.parent) as tmp:
        root = Path(tmp) / "site"
        pages_snapshot.snapshot(root)
        index = (root / FORECAST / "index.json").read_bytes()
        copy_editions(lambda path: pages_snapshot.fetch(f"{SPATIAL}/{path}", allow_staging=False),
                      root / SPATIAL, index)
        pages_snapshot.verify(root, retries=1)
        if output.exists():
            raise FileExistsError(output)
        root.rename(output)


def assemble(browser, output, *, prior=None, now=None):
    """Package an already restored browser tree and its matching grids in isolation."""
    if output.exists():
        raise FileExistsError(output)
    with TemporaryDirectory(dir=output.parent) as tmp:
        work = Path(tmp)
        root = work / "browser"
        # Archives may include the independent staging site. Never carry its
        # previous forecast tree into the reconstructed public root.
        shutil.copytree(browser, root, ignore=lambda path, names: ["staging"] if Path(path) == browser else [])
        spatial = root / SPATIAL
        if spatial.exists():
            raise ValueError("Expected a clean restored forecast tree")
        staging = work / "private"
        forecasts = root / FORECAST
        reachable = set(verified_files(forecasts))
        if any(p not in reachable for p in forecasts.rglob("*") if p.is_file()):
            raise ValueError("Unexpected unreferenced forecast file")
        index = (forecasts / "index.json").read_bytes()
        if prior is not None:
            old_index = (prior / FORECAST / "index.json").read_bytes()
            copy_editions(lambda path: (prior / SPATIAL / path).read_bytes(), staging, old_index)
        if prior is None or index != old_index:
            stage(work, staging, now=now)
        # Code releases can retain expired bytes. Only a verified fresh build
        # may advance the model pointer. Never ship private locks or older files.
        copy_editions(lambda path: (staging / path).read_bytes(), spatial, index)
        root.rename(output)
