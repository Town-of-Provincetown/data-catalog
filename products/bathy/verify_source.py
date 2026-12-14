"""Check the original CCS GeoTIFF locally without publishing a path or file."""

import argparse
import hashlib
import json
from pathlib import Path


def matches(path, source):
    if path.stat().st_size != source["bytes"]:
        return False
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest() == source["sha256"]


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("raster", type=Path)
    args = parser.parse_args()
    comparison = Path(__file__).resolve().parents[2] / "inventory/bathy/comparison.json"
    try:
        if not matches(args.raster, json.loads(comparison.read_text())["source_geotiff"]):
            raise SystemExit("Wrong size or SHA-256. Keep this file separate from the source.")
    except OSError:
        raise SystemExit("Unable to read the comparison or raster.") from None
    print("Original CCS GeoTIFF size and SHA-256 match.")
