import csv
import hashlib
import json
import re
import tempfile
import unittest
from pathlib import Path

from scripts.catalog.checks import geospatial, integrity, publication
from scripts.catalog.data import ROOT, Catalog, load


class QgisCatalogTests(unittest.TestCase):
    def setUp(self):
        self.project = load(ROOT / "products/qgis/records/projects.harbor/2026-12-14.1.json")
        self.deps = load(ROOT / "inventory/qgis/dependencies.json")
        with (ROOT / "products/qgis/data/qgis_layer_dependencies.csv").open(encoding="utf-8", newline="") as f:
            self.rows = list(csv.DictReader(f))

    def test_isolated_catalog_checks_with_upstream_stubs(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "inventory/coverage").mkdir(parents=True)
            (root / "inventory/coverage/keys.json").write_text(json.dumps(["qgis"]), encoding="utf-8")
            (root / "inventory/qgis").mkdir(parents=True)
            (root / "inventory/qgis/dependencies.json").write_text(json.dumps(self.deps), encoding="utf-8")

            dst = root / "products/qgis/records/projects.harbor/2026-12-14.1.json"
            dst.parent.mkdir(parents=True, exist_ok=True)
            dst.write_text(json.dumps(self.project), encoding="utf-8")

            csv_dst = root / "products/qgis/data/qgis_layer_dependencies.csv"
            csv_dst.parent.mkdir(parents=True, exist_ok=True)
            csv_dst.write_bytes((ROOT / "products/qgis/data/qgis_layer_dependencies.csv").read_bytes())

            # Stub all declared upstream reads so isolated integrity() can run cleanly
            owner_map = {
                "terrain.bathymetry-edited": "bathy",
                "survey.sidescan": "sonar",
                "survey.targets": "sonar",
                "coast.eelgrass-survey": "habitat",
                "coast.habitat": "habitat",
                "boundaries.reference": "habitat",
                "chart.archive": "habitat",
                "harbor.mooring-evidence": "mooring",
                "harbor.field-design": "mooring",
                "harbor.reconstruction": "marina",
                "harbor.float-layout": "marina",
                "imagery.aerial": "world",
                "imagery.satellite": "world",
            }
            for read in self.deps["reads"]:
                uid = read["id"]
                owner = owner_map[uid]
                stub = {
                    **self.project,
                    "id": uid,
                    "owner": owner,
                    "consumers": [owner, "qgis"],
                    "role": "source",
                    "distribution": {"kind": "metadata", "reason": f"Isolated upstream stub for {uid}"},
                    "status": "candidate",
                }
                s_dst = root / "products" / owner / "records" / uid / f"{read['edition']}.json"
                s_dst.parent.mkdir(parents=True, exist_ok=True)
                s_dst.write_text(json.dumps(stub), encoding="utf-8")

            catalog = Catalog.read(root)
            integrity(catalog)
            geospatial(catalog)
            publication(catalog)

    def test_scope_is_pinned_to_the_redacted_inventory(self):
        scope = load(ROOT / "inventory/qgis/scope.json")
        path = ROOT / "products/qgis/data/qgis_layer_dependencies.csv"
        self.assertEqual(scope["manifest_sha256"], hashlib.sha256(path.read_bytes()).hexdigest())
        self.assertEqual(scope["edition"], self.project["edition"])
        self.assertEqual(scope["project"], self.project["id"])
        self.assertFalse(scope["owner_input_required"])
        self.assertEqual(scope["disposition"], "preserve_only")
        self.assertEqual(scope["applies_to"], ["V1", "V2"])
        self.assertEqual(len(self.rows), 55)
        exclusions = scope["excluded_layer_indices"]
        indices = [i for group in exclusions.values() for i in group]
        self.assertEqual(len(indices), len(set(indices)))
        def matching(field, values):
            return sorted(int(r["layer_index"]) for r in self.rows if r[field] in values)

        self.assertEqual(exclusions["retired_qfield"], matching("resolution_status", {"resolved_retired_qfield_copy"}))
        self.assertEqual(exclusions["temporary_session"], matching("resolution_status", {"unresolved_ephemeral"}))
        self.assertEqual(exclusions["deferred_moorings"], matching("catalog_id", {"harbor.mooring-evidence", "harbor.field-design"}))
        remaining = [r for r in self.rows if int(r["layer_index"]) not in indices]
        self.assertEqual(len(remaining), 41)
        self.assertFalse(any(r["resolution_status"].startswith("unresolved") for r in remaining))

    def test_bathymetry_bindings_preserved(self):
        bathy = [r for r in self.rows if r["catalog_id"] == "terrain.bathymetry-edited"]
        self.assertEqual(len(bathy), 2)
        self.assertEqual({r["layer_name"] for r in bathy}, {"2025_PtownH_bathy_50cm_rev0", "Hillshade"})

    def test_styles_joins_forms_and_print_layouts_inventory(self):
        # 55 layers: 29 vector renderer-v2, 21 rasterrenderer, 4 KMZ folder-tables + 1 group with none
        vector_renderers = [r for r in self.rows if r["layer_type"] == "vector" and r["style_renderer"] != "none"]
        raster_renderers = [r for r in self.rows if r["layer_type"] == "raster" and r["style_renderer"] != "none"]
        self.assertEqual(len(vector_renderers), 29)
        self.assertEqual(len(raster_renderers), 21)
        self.assertEqual(sum(1 for r in self.rows if r["editor_layout"] == "generatedlayout"), 33)
        self.assertTrue(all(int(r["vector_joins"]) == 0 for r in self.rows))
        self.assertIn("0 print layouts", self.project["quality"])

    def test_strict_path_redaction_across_qgis_files(self):
        # Construct forbidden internal folder prefixes dynamically to avoid false self-matches
        forbidden_patterns = [
            " ".join(["01", "Source", "Data"]),
            " ".join(["02", "Working", "Data"]),
            " ".join(["03", "QGIS", "Projects"]),
            " ".join(["04", "QField"]),
            " ".join(["05", "Exports"]),
            "One" + "Drive",
            "-".join(["local", "agent", "mode", "sessions"]),
        ]
        for area in ("inventory/qgis", "products/qgis"):
            for path in (ROOT / area).rglob("*"):
                if not path.is_file() or "__pycache__" in path.parts or path.suffix == ".pyc":
                    continue
                text = path.read_text(encoding="utf-8")
                for pat in forbidden_patterns:
                    self.assertNotRegex(text, re.compile(re.escape(pat), re.IGNORECASE), f"{path} leaked {pat}")


if __name__ == "__main__":
    unittest.main()
