"""Checks of the published map layer list (browser/maps/layers.json)."""

from __future__ import annotations

import json
import re
import unittest
from pathlib import Path

from jsonschema import Draft202012Validator

ROOT = Path(__file__).resolve().parents[2]
LIST = json.loads((ROOT / "browser/maps/layers.json").read_text(encoding="utf-8"))
SCHEMA = json.loads((ROOT / "maps/schema/v1/layer-list.schema.json").read_text(encoding="utf-8"))
MANIFEST = json.loads((ROOT / "browser/maps/manifest.json").read_text(encoding="utf-8"))
STYLES = (ROOT / "maps/client/styles.mjs").read_text(encoding="utf-8").lower()


class LayerListTests(unittest.TestCase):
    def test_matches_schema(self) -> None:
        Draft202012Validator.check_schema(SCHEMA)
        self.assertEqual([e.message for e in Draft202012Validator(SCHEMA).iter_errors(LIST)], [])

    def test_ids_are_unique(self) -> None:
        ids = [layer["id"] for layer in LIST["layers"]]
        self.assertEqual(len(ids), len(set(ids)))

    def test_layers_exist_in_the_manifest_and_can_be_drawn(self) -> None:
        assets = {asset["id"]: asset for asset in MANIFEST["assets"]}
        for layer in LIST["layers"]:
            with self.subTest(layer=layer["id"]):
                asset = assets[layer["asset"]]
                self.assertIn((asset["kind"], asset["format"]), {("vector", "pmtiles"), ("raster", "pmtiles"), ("raster", "xyz")})
                self.assertEqual(asset["kind"] == "vector", "source_layer" in layer)
                if "source_layer" in layer:
                    self.assertIn(layer["source_layer"], asset["source_layers"])

    def test_legend_colors_match_the_catalog_map(self) -> None:
        for layer in LIST["layers"]:
            draw = layer.get("draw", {})
            for value in draw.get("color_by", {}).get("values", []):
                with self.subTest(layer=layer["id"], value=value["value"]):
                    self.assertIn(value["color"].lower(), STYLES)

    def test_schema_refuses_unsafe_values(self) -> None:
        for change in ({"manifest_url": "http://example.org/a.json"}, {"layers": []}, {"schema_version": 2}):
            with self.subTest(change=change):
                self.assertTrue(list(Draft202012Validator(SCHEMA).iter_errors({**LIST, **change})))
        self.assertIsNone(re.fullmatch(SCHEMA["$defs"]["color"]["pattern"].strip("^$"), "url(x)"))


if __name__ == "__main__":
    unittest.main()
