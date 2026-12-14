"""Run from the repository root with python -m scripts.catalog."""

import argparse
import csv
import sys
import tempfile
import unittest
from pathlib import Path

from shapely.errors import ShapelyError

from .checks import geospatial, integrity, publication
from .data import ROOT, Catalog, require

CHECKS = {"integrity": integrity, "geospatial": geospatial, "publication": publication}


def run():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("check", nargs="?", default="all", choices=["all", "schema", *CHECKS, "build"])
    parser.add_argument("--out", type=Path, help="new review directory outside the checkout")
    args = parser.parse_args()
    build = args.check in ("all", "build")
    if args.out and (not build or args.out.resolve().is_relative_to(ROOT)):
        parser.error("--out requires build or all and a path outside the checkout")
    catalog = Catalog.read()
    print(f"schema passed for {len(catalog.records)} records and {len(catalog.manifests)} manifests")
    for name, check in CHECKS.items():
        if build or args.check == name:
            check(catalog)
            print(f"{name} passed")
    if build:
        suite = unittest.defaultTestLoader.discover(str(ROOT / "tests/catalog"))
        require(suite.countTestCases(), "missing validator tests")
        if not unittest.TextTestRunner().run(suite).wasSuccessful():
            return 1
        outputs = catalog.outputs()
        require(outputs == Catalog.read().outputs(), "inconsistent output across builds")
        if args.out:
            args.out.mkdir()
        directory = args.out or Path(tempfile.mkdtemp(prefix="catalog-"))
        for name, text in outputs.items():
            (directory / name).write_text(text, encoding="utf-8", newline="\n")
        print(f"Review files in {directory}")
        print(outputs["summary.md"].splitlines()[-2:])
    return 0


if __name__ == "__main__":
    try:
        sys.exit(run())
    except (OSError, ValueError, TypeError, KeyError, AttributeError, csv.Error, ShapelyError) as error:
        # Keep input values out of public logs when a library fails on malformed data.
        message = str(error) if type(error) is ValueError else type(error).__name__
        print(f"Catalog validation failed. {message}", file=sys.stderr)
        sys.exit(1)
