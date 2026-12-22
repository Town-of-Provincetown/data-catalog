"""Use the recorded Dec 15 source window. No private candidates or external reads."""
from copy import deepcopy
from hashlib import sha256
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory
import unittest

from forecast.spatial.rolling import (
    UNITS, encode, parse_utc, read, stage, validate_view, verify_edition,
)

ROOT = Path(__file__).resolve().parents[2]
NOW = parse_utc("2026-12-15T02:00:00Z")


class RollingSpatialTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.output = self.root / "out"
        self.fc = self.root / "browser/data/forecasts"
        shutil.copytree(ROOT / "browser/data/forecasts", self.fc)
        self.index = self.fc / "index.json"

    def test_idempotent_build_retains_previous_and_rejects_tampering(self):
        digest = stage(self.root, self.output, now=NOW)
        first = self.output / "editions" / digest
        manifest = verify_edition(first, digest)
        self.assertEqual(len(manifest["runs"]), 11)
        self.assertEqual(len(manifest["assets"]), 3)
        for asset in manifest["assets"]:
            pack = read(first / asset["path"])
            for model in pack["models"].values():
                for region, view in model["views"].items():
                    subset = self.fc / "runs" / model["dataset"] / model["run_id"] / pack["layer"] / (region + ".json")
                    self.assertEqual(view["data"], read(subset)["data"])
        # A second serialization of the index tests identity, not a new provider run.
        self.index.write_bytes(encode(read(self.index)))
        second = stage(self.root, self.output, now=NOW)
        self.assertNotEqual(second, digest)
        self.assertEqual(stage(self.root, self.output, now=NOW), second)
        latest = self.output / "latest.json"
        self.assertEqual(read(latest)["previous_sha256"], digest)
        verify_edition(first, digest)
        (self.output / "editions" / second / "weather-mslp.json").write_bytes(b"tampered")
        with self.assertRaisesRegex(ValueError, "Checksum mismatch"):
            stage(self.root, self.output, now=NOW)
        self.assertEqual(read(latest)["sha256"], second)

    def test_reject_internally_mixed_archive_even_with_updated_checksums(self):
        digest = stage(self.root, self.output, now=NOW)
        folder = self.output / "editions" / digest
        manifest = read(folder / "manifest.json")
        asset = next(a for a in manifest["assets"] if a["id"] == "weather.mslp")
        path = folder / asset["path"]
        pack = read(path)
        for field, value in (("edition", "2026-11-01.2"), ("synthetic", True), ("models", {})):
            with self.subTest(field=field):
                body = encode({**pack, field: value})
                path.write_bytes(body)
                asset["sha256"] = sha256(body).hexdigest()
                doc = encode(manifest)
                (folder / "manifest.json").write_bytes(doc)
                with self.assertRaisesRegex(ValueError, "Pack metadata mismatch"):
                    verify_edition(folder, sha256(doc).hexdigest())

    def test_failed_build_never_sets_pointer(self):
        with self.assertRaisesRegex(ValueError, "Expired"):
            stage(self.root, self.output, now=parse_utc("2026-12-15T04:00:00Z"))
        index = read(self.index)
        entry = index["datasets"]["forecast.wind.gfs"]
        entry["issued_at"] = "2026-12-15T01:00:00Z"
        self.index.write_bytes(encode(index))
        with self.assertRaisesRegex(ValueError, "Mixed cycle"):
            stage(self.root, self.output, now=NOW)
        entry["synthetic"] = True
        self.index.write_bytes(encode(index))
        with self.assertRaises(ValueError):
            stage(self.root, self.output, now=NOW)
        self.index.unlink()
        with self.assertRaises(FileNotFoundError):
            stage(self.root, self.output, now=NOW)
        self.assertFalse((self.output / "latest.json").exists())

    def test_reject_wrong_units_axis_direction_and_coverage(self):
        path = next(self.fc.glob("runs/forecast.wind.hrrr/*/wind/north-atlantic.json"))
        for mode in ("units", "axis", "direction", "coverage"):
            with self.subTest(mode=mode):
                src = read(path)
                if mode == "units":
                    src["units"]["u10_ms"] = "mph"
                elif mode == "axis":
                    src["grid"]["longitudes"].reverse()
                elif mode == "direction":
                    src["conventions"]["direction_convention"] = "toward"
                else:
                    src["data"]["wind_gust_kt"][-1][-1] = 0
                with self.assertRaises(ValueError):
                    validate_view("wind", "hrrr", "north-atlantic", deepcopy(src), src, UNITS["wind"])
