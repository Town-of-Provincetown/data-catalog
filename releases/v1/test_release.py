"""Deterministic verification suite for Provincetown Data Catalog v1.0.0."""

from __future__ import annotations

import csv
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.catalog.checks import PRIVATE  # noqa: E402
from scripts.catalog.data import MAX_BYTES  # noqa: E402

RELEASE_DIR = ROOT / "releases" / "v1"


def _tmp_base() -> str | None:
    if os.name == "posix" and Path("/private/tmp").is_dir():
        return os.environ.get("TMPDIR") or "/private/tmp"
    return None


class ReleaseV1Tests(unittest.TestCase):
    def test_double_build_equivalence_and_clean_coverage(self) -> None:
        env = os.environ.copy()
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        tmp_base = _tmp_base()
        if tmp_base:
            env["TMPDIR"] = tmp_base
        with (
            tempfile.TemporaryDirectory(dir=tmp_base) as d1,
            tempfile.TemporaryDirectory(dir=tmp_base) as d2,
            tempfile.TemporaryDirectory(dir=tmp_base) as d3,
            tempfile.TemporaryDirectory(dir=tmp_base) as d4,
        ):
            v1_out1 = Path(d1) / "v1-build-1"
            v1_out2 = Path(d2) / "v1-build-2"
            for out in (v1_out1, v1_out2):
                res = subprocess.run(
                    [sys.executable, "-B", "-m", "scripts.catalog", "build", "--frozen-v1", "--out", str(out)],
                    cwd=ROOT,
                    env=env,
                    capture_output=True,
                    text=True,
                    check=False,
                )
                self.assertEqual(res.returncode, 0, f"Frozen V1 build failed: {res.stdout}\n{res.stderr}")

            for name in ("index.json", "coverage.json", "summary.md"):
                b1 = (v1_out1 / name).read_bytes()
                b2 = (v1_out2 / name).read_bytes()
                rel_bytes = (RELEASE_DIR / name).read_bytes()
                self.assertEqual(b1, b2, f"Non-deterministic frozen V1 output for {name}")
                self.assertEqual(
                    b1,
                    rel_bytes,
                    f"releases/v1/{name} does not match pinned V1 build output",
                )

            # Separately verify full working catalog build determinism and clean coverage
            work1 = Path(d3) / "work-build-1"
            work2 = Path(d4) / "work-build-2"
            for out in (work1, work2):
                res = subprocess.run(
                    [sys.executable, "-B", "-m", "scripts.catalog", "build", "--out", str(out)],
                    cwd=ROOT,
                    env=env,
                    capture_output=True,
                    text=True,
                    check=False,
                )
                self.assertEqual(res.returncode, 0, f"Working catalog build failed: {res.stdout}\n{res.stderr}")
            for name in ("index.json", "coverage.json", "summary.md"):
                self.assertEqual((work1 / name).read_bytes(), (work2 / name).read_bytes())

            coverage = json.loads((RELEASE_DIR / "coverage.json").read_text(encoding="utf-8"))
            self.assertEqual(coverage["missing"], [])
            self.assertEqual(coverage["unexpected"], [])

    def test_checksums_and_manifest_parity(self) -> None:
        checksum_lines = [
            line.strip()
            for line in (RELEASE_DIR / "checksums.sha256").read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]
        parsed: dict[str, str] = {}
        for line in checksum_lines:
            digest, rel_path = line.split("  ", 1)
            self.assertRegex(digest, r"^[0-9a-f]{64}$")
            target = ROOT / rel_path
            self.assertTrue(target.is_file(), f"Missing checksummed file: {rel_path}")
            actual = hashlib.sha256(target.read_bytes()).hexdigest()
            self.assertEqual(actual, digest, f"SHA-256 mismatch for {rel_path}")
            parsed[rel_path] = digest

        index = json.loads((RELEASE_DIR / "index.json").read_text(encoding="utf-8"))
        manifest = json.loads((RELEASE_DIR / "manifest.json").read_text(encoding="utf-8"))

        self.assertEqual(manifest["schema_version"], 1)
        self.assertEqual(manifest["release_version"], "v1.0.0")
        self.assertEqual(manifest["counts"]["total_records"], 80)
        self.assertEqual(manifest["counts"]["unique_logical_ids"], 79)
        self.assertEqual(manifest["counts"]["total_manifests"], 30)
        self.assertEqual(manifest["counts"]["total_manifest_reads"], 137)
        self.assertEqual(manifest["counts"]["supersedes_edges"], 1)
        self.assertEqual(len(index["records"]), 80)
        self.assertEqual(len({r["id"] for r in index["records"]}), 79)
        self.assertEqual(len(index["dependencies"]), 30)
        self.assertEqual(manifest["counts"]["approved_records"], 67)
        self.assertEqual(manifest["counts"]["candidate_records"], 11)
        self.assertEqual(manifest["counts"]["excluded_records"], 2)
        self.assertEqual(manifest["counts"]["gis_register_recount"]["total_rows"], 33)

        expected_release_files = {
            "releases/v1/index.json",
            "releases/v1/coverage.json",
            "releases/v1/summary.md",
            "releases/v1/manifest.json",
        }
        expected_data_files = {
            f"products/{r['owner']}/{r['distribution']['path']}"
            for r in index["records"]
            if r["distribution"]["kind"] == "file"
        }
        self.assertEqual(len(expected_data_files), 39)
        self.assertEqual(set(parsed.keys()), expected_release_files | expected_data_files)

        manifest_files = {entry["path"]: entry["sha256"] for entry in manifest["file_artifacts"]}
        self.assertEqual(set(manifest_files.keys()), expected_data_files)
        for path, sha in manifest_files.items():
            self.assertEqual(sha, parsed[path])

    def test_no_private_leakage_or_withheld_fields(self) -> None:
        files_to_scan = [p for p in RELEASE_DIR.rglob("*") if p.is_file()] + [
            ROOT / "README.md",
            ROOT / "docs" / "inventory.md",
        ]
        for path in files_to_scan:
            self.assertFalse(path.is_symlink(), f"Unexpected symlink: {path}")
            self.assertLessEqual(path.stat().st_size, MAX_BYTES, f"Oversized file: {path}")
            text = path.read_text(encoding="utf-8")
            self.assertNotIn("\0", text, f"NUL byte found in {path}")
            match = PRIVATE.search(text)
            self.assertIsNone(match, f"PRIVATE pattern matched in {path}: {match}")

        # Verify PRIVATE catches dynamically constructed negative tokens without storing literals.
        synthetic_pii_field = "_".join(("owner", "name"))
        synthetic_path = "/" + "Users" + "/sample/file.txt"
        self.assertIsNotNone(PRIVATE.search(synthetic_pii_field))
        self.assertIsNotNone(PRIVATE.search(synthetic_path))

        index = json.loads((RELEASE_DIR / "index.json").read_text(encoding="utf-8"))
        manifest = json.loads((RELEASE_DIR / "manifest.json").read_text(encoding="utf-8"))

        for rec in index["records"]:
            if rec["status"] in ("candidate", "excluded"):
                self.assertEqual(
                    rec["distribution"]["kind"],
                    "metadata",
                    f"Non-approved record {rec['id']} must be metadata-only",
                )
                self.assertNotIn("path", rec["distribution"])
                self.assertNotIn("url", rec["distribution"])
            elif rec["distribution"]["kind"] == "file":
                artifact = ROOT / "products" / rec["owner"] / rec["distribution"]["path"]
                allowed = set(rec["rights"]["fields"])
                fmt = rec["distribution"]["format"]
                if fmt == "csv":
                    with artifact.open(encoding="utf-8", newline="") as handle:
                        header = next(csv.reader(handle, strict=True))
                    self.assertTrue(set(header) <= allowed, f"Unexpected columns in {artifact}")
                elif fmt == "geojson":
                    gj = json.loads(artifact.read_text(encoding="utf-8"))
                    for feat in gj["features"]:
                        self.assertTrue(
                            set(feat["properties"].keys()) <= allowed,
                            f"Unexpected GeoJSON properties in {artifact}",
                        )
                elif fmt == "json":
                    data = json.loads(artifact.read_text(encoding="utf-8"))
                    rows = data if isinstance(data, list) else [data]
                    for row in rows:
                        self.assertTrue(
                            set(row.keys()) <= allowed,
                            f"Unexpected JSON keys in {artifact}",
                        )

        self.assertEqual(
            manifest["quarantined_and_excluded"]["excluded_records"],
            [
                "harbor.mooring-evidence@2026-12-14.0",
                "property.structures-2025@2026-12-14.1",
            ],
        )
        self.assertEqual(len(manifest["quarantined_and_excluded"]["candidate_records"]), 11)

    def test_independent_offline_fresh_user_reads(self) -> None:
        """Simulate a fresh user copying release assets to an isolated temp dir with zero consumer checkouts."""
        staged_assets = {
            "index.json": RELEASE_DIR / "index.json",
            "parcel_join_sample.geojson": ROOT / "products" / "parcels" / "data" / "parcel_join_sample.geojson",
            "long_point_shoreline.geojson": ROOT / "products" / "replay" / "data" / "long_point_shoreline.geojson",
            "meeting_pack_assets.csv": ROOT / "products" / "pack" / "data" / "meeting_pack_assets.csv",
            "wind-field-sample.csv": ROOT / "products" / "wind" / "data" / "wind-field-sample.csv",
            "workshop-examples.json": ROOT / "products" / "design" / "data" / "workshop-examples.json",
        }
        with tempfile.TemporaryDirectory(dir=_tmp_base()) as tmp_dir:
            iso = Path(tmp_dir)
            for name, src in staged_assets.items():
                shutil.copy2(src, iso / name)

            old_cwd = Path.cwd()
            try:
                os.chdir(iso)
                idx = json.loads(Path("index.json").read_text(encoding="utf-8"))
                by_id = {
                    r["id"]: r
                    for r in idx["records"]
                    if r["status"] == "approved"
                }

                def read_verified(rec_id: str, filename: str) -> bytes:
                    rec = by_id[rec_id]
                    self.assertEqual(rec["status"], "approved")
                    self.assertEqual(rec["distribution"]["kind"], "file")
                    raw = Path(filename).read_bytes()
                    self.assertEqual(
                        hashlib.sha256(raw).hexdigest(),
                        rec["distribution"]["sha256"],
                        f"SHA-256 mismatch for {rec_id}",
                    )
                    return raw

                # 1. Static file layers (property.parcels, coast.shoreline)
                parcels_gj = json.loads(read_verified("property.parcels", "parcel_join_sample.geojson"))
                self.assertEqual(len(parcels_gj["features"]), 4)
                for feat in parcels_gj["features"]:
                    self.assertEqual(feat["geometry"]["type"], "Polygon")
                    self.assertIn("loc_id", feat["properties"])

                shore_gj = json.loads(read_verified("coast.shoreline", "long_point_shoreline.geojson"))
                self.assertEqual(len(shore_gj["features"]), 11)
                self.assertEqual(
                    {f["properties"]["survey_year"] for f in shore_gj["features"]},
                    {1933, 1994, 2018},
                )

                # 2. Service descriptor (water.observed)
                obs = by_id["water.observed"]
                self.assertEqual(obs["status"], "approved")
                self.assertEqual(obs["distribution"]["kind"], "service")
                self.assertEqual(
                    obs["distribution"]["url"],
                    "https://api.water.noaa.gov/nwps/v1/gauges/pvhm3/stageflow",
                )
                self.assertEqual(obs["distribution"]["max_age_seconds"], 1200)
                self.assertEqual(
                    obs["spatial"]["vertical"],
                    {"datum": "MLLW", "epoch": "1983-2001", "units": "ft", "positive": "up"},
                )

                # 3. Offline packages (views.meeting-pack, demo.wind-field, demo.workshop)
                pack_rows = list(
                    csv.DictReader(
                        read_verified("views.meeting-pack", "meeting_pack_assets.csv")
                        .decode("utf-8")
                        .splitlines()
                    )
                )
                self.assertEqual(len(pack_rows), 125)
                self.assertEqual(sum(int(r["bytes"]) for r in pack_rows), 10521849)

                self.assertTrue(by_id["demo.wind-field"]["synthetic"])
                wind_rows = list(
                    csv.DictReader(
                        read_verified("demo.wind-field", "wind-field-sample.csv")
                        .decode("utf-8")
                        .splitlines()
                    )
                )
                self.assertEqual(len(wind_rows), 72)
                self.assertEqual({r["model"] for r in wind_rows}, {"ECMWF", "GFS", "HRRR", "ICON"})

                self.assertTrue(by_id["demo.workshop"]["synthetic"])
                workshop_items = json.loads(read_verified("demo.workshop", "workshop-examples.json"))
                self.assertEqual(len(workshop_items), 15)
                self.assertEqual(
                    {item["study_domain"] for item in workshop_items},
                    {"Water", "Land", "Services"},
                )
            finally:
                os.chdir(old_cwd)


if __name__ == "__main__":
    unittest.main()
