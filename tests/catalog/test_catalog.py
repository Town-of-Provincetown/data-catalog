import hashlib
import json
import tempfile
import unittest
from pathlib import Path

from scripts.catalog.checks import geospatial, integrity, publication
from scripts.catalog.data import ROOT, Catalog, load

SAMPLES = ROOT / "examples/standards"


def save(path, item):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(item), encoding="utf-8")


class CatalogTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        save(self.root / "inventory/coverage/keys.json", ["wind", "water", "parcels"])
        self.manifest = self.root / "inventory/wind/dependencies.json"
        save(self.manifest, load(SAMPLES / "dependencies.json"))
        self.gauge = load(SAMPLES / "gauge.json")
        self.parcel = load(SAMPLES / "parcel.json")
        self.flow = load(SAMPLES / "timeline.json")
        for r in (self.gauge, self.parcel, self.flow):
            self.save_record(r)
        self.csv = self.root / "products/wind/data/timeline.csv"
        self.csv.parent.mkdir()
        self.csv.write_bytes((SAMPLES / "data/timeline.csv").read_bytes())

    def save_record(self, r):
        path = self.root / "products" / r["owner"] / "records" / r["id"] / (r["edition"] + ".json")
        save(path, r)
        return path

    def test_clean_offline_build_and_coverage(self):
        catalog = Catalog.read(self.root)
        for check in (integrity, geospatial, publication):
            check(catalog)
        output = catalog.outputs()
        self.assertEqual(output, Catalog.read(self.root).outputs())
        self.assertEqual(json.loads(output["coverage.json"])["missing"], ["parcels", "water"])
        self.assertEqual(
            [r["id"] for r in json.loads(output["index.json"])["records"]],
            ["example.gauge", "example.parcels", "example.timeline"],
        )

    def test_invalid_fixtures(self):
        for name in ("missing-rights", "false-observation"):
            with self.subTest(name=name):
                path = self.save_record(load(SAMPLES / "invalid" / (name + ".json")))
                with self.assertRaisesRegex(ValueError, "failed"):
                    Catalog.read(self.root)
                path.unlink()

    def test_conflicting_owner(self):
        self.save_record(load(SAMPLES / "invalid/conflicting-id.json"))
        with self.assertRaisesRegex(ValueError, "conflicting owners"):
            integrity(Catalog.read(self.root))

    def test_invalid_ids_and_dates(self):
        for field, bad in (("id", "Parcel 1"), ("retrieved_at", "2026-02-31T00:00:00Z")):
            path = self.save_record({**self.parcel, field: bad})
            with self.assertRaises(ValueError):
                Catalog.read(self.root)
            path.unlink()

    def test_dependencies(self):
        self.flow["parents"] = [{"id": "missing", "edition": "1"}]
        self.save_record(self.flow)
        with self.assertRaisesRegex(ValueError, "unresolved edition"):
            integrity(Catalog.read(self.root))
        self.flow["parents"] = [{"id": self.flow["id"], "edition": self.flow["edition"]}]
        self.save_record(self.flow)
        with self.assertRaisesRegex(ValueError, "cyclic"):
            integrity(Catalog.read(self.root))

    def test_unknown_read(self):
        self.save_record(self.gauge).unlink()
        with self.assertRaisesRegex(ValueError, "unresolved read"):
            integrity(Catalog.read(self.root))

    def test_unresolved_artifact_and_checksum(self):
        self.csv.write_text("hour,speed_kt\n0,44\n")
        with self.assertRaisesRegex(ValueError, "checksum"):
            integrity(Catalog.read(self.root))
        self.csv.unlink()
        with self.assertRaisesRegex(ValueError, "missing"):
            integrity(Catalog.read(self.root))

    def test_unsafe_artifact_paths(self):
        self.flow["distribution"]["path"] = "data/../../unapproved.csv"
        self.save_record(self.flow)
        with self.assertRaisesRegex(ValueError, "unsafe distribution"):
            integrity(Catalog.read(self.root))

    def test_undeclared_columns(self):
        self.csv.write_text("hour,details\n0,unapproved\n")
        with self.assertRaisesRegex(ValueError, "columns"):
            publication(Catalog.read(self.root))

    def test_private_content(self):
        for text in ("/Users/example/folder", "person@example.org", "https://localhost/settings"):
            self.gauge["citation"] = text
            self.save_record(self.gauge)
            with self.assertRaisesRegex(ValueError, "private"):
                publication(Catalog.read(self.root))

    def test_unsafe_link(self):
        self.gauge["distribution"]["url"] = "https://192.168.1.1/station"
        self.save_record(self.gauge)
        with self.assertRaisesRegex(ValueError, "private"):
            publication(Catalog.read(self.root))

    def test_restricted_file(self):
        self.flow["rights"]["access"] = "restricted"
        self.save_record(self.flow)
        with self.assertRaises(ValueError):
            Catalog.read(self.root)

    def test_unknown_rights_and_provenance(self):
        self.parcel["rights"]["evidence"] = "unknown"
        self.parcel["provider"] = "unknown"
        self.save_record(self.parcel)
        with self.assertRaisesRegex(ValueError, "rights"):
            publication(Catalog.read(self.root))
        with self.assertRaisesRegex(ValueError, "provider"):
            integrity(Catalog.read(self.root))

    def test_snapshot_cannot_claim_live_status(self):
        self.flow.update(
            synthetic=False,
            title="Live readings",
            time={"meaning": "observation", "basis": "UTC", "observed_at": "2025-01-01T00:00:00Z"},
        )
        self.save_record(self.flow)
        with self.assertRaisesRegex(ValueError, "live"):
            integrity(Catalog.read(self.root))

    def test_unregistered_and_large_files(self):
        extra = self.csv.with_name("unregistered.csv")
        extra.write_text("x\n")
        with self.assertRaisesRegex(ValueError, "unregistered"):
            publication(Catalog.read(self.root))
        with extra.open("wb") as handle:
            handle.truncate(6 * 1024 * 1024)
        with self.assertRaisesRegex(ValueError, "oversized"):
            publication(Catalog.read(self.root))

    def test_incompatible_height(self):
        self.parcel["parents"] = [{"id": self.gauge["id"], "edition": self.gauge["edition"]}]
        for field, value in (("datum", "NAVD88"), ("units", "m"), ("epoch", "unknown")):
            self.parcel["spatial"]["vertical"] = {**self.gauge["spatial"]["vertical"], field: value}
            self.save_record(self.parcel)
            with self.assertRaisesRegex(ValueError, "vertical"):
                geospatial(Catalog.read(self.root))

    def test_horizontal_units_and_bounds(self):
        for field, value in (
            ("horizontal_units", "metre"),
            ("native_crs", "EPSG:999999"),
            ("bbox_wgs84", [-70, 180, -70, 190]),
        ):
            self.save_record({**self.gauge, "spatial": {**self.gauge["spatial"], field: value}})
            with self.assertRaises(ValueError):
                geospatial(Catalog.read(self.root))

    def test_geojson(self):
        self.flow["spatial"] = self.gauge["spatial"]
        file = self.csv.with_suffix(".geojson")
        self.csv.unlink()
        feature = {
            "type": "Feature",
            "geometry": {"type": "Point", "coordinates": [-70.2, 42.02]},
            "properties": {"speed_kt": 20},
        }
        for coords, valid in (([-70.2, 42.02], True), ([42.02, -70.2], False), ([], False)):
            feature["geometry"]["coordinates"] = coords
            save(file, {"type": "FeatureCollection", "features": [feature]})
            self.flow["distribution"].update(
                format="geojson",
                path="data/timeline.geojson",
                sha256=hashlib.sha256(file.read_bytes()).hexdigest(),
            )
            self.save_record(self.flow)
            catalog = Catalog.read(self.root)
            if valid:
                for check in (integrity, geospatial, publication):
                    check(catalog)
            else:
                with self.assertRaises(ValueError):
                    geospatial(catalog)
