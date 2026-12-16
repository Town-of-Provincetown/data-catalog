"""Comprehensive unit and CLI tests for v1 map manifests and geographic metadata (#191)."""

from __future__ import annotations

import copy
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator

from maps import (
    MANIFEST_SCHEMA_PATH,
    PRIVATE,
    SCHEMA_VERSION,
    ManifestLoadError,
    assert_valid_manifest,
    find_catalog_root,
    get_asset,
    iter_assets,
    load_catalog_records,
    load_json_strict,
    load_manifest_file,
    load_schema,
    serialize_manifest,
    validate_manifest,
    validate_manifest_file,
)
from scripts.catalog import checks as catalog_checks

REPO_ROOT = Path(__file__).resolve().parents[2]
EXAMPLES_DIR = REPO_ROOT / "maps" / "examples" / "v1"
INVALID_DIR = EXAMPLES_DIR / "invalid"
EMPTY_SHA256 = "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855"


def _minimal_hosted_vector_manifest() -> dict[str, Any]:
    return {
        "schema_version": 1,
        "manifest_id": "test-vector-basemap",
        "edition": "2026-12-14.1",
        "published_at": "2026-12-14T19:15:00Z",
        "assets": [
            {
                "id": "basemap.test-layer",
                "edition": "2026-12-14.1",
                "kind": "vector",
                "format": "pmtiles",
                "quantity": "basemap",
                "delivery_mode": "hosted",
                "url": "https://maps.example.org/v1/maps/editions/basemap.test-layer/2026-12-14.1/layer.pmtiles",
                "sha256": EMPTY_SHA256,
                "size_bytes": 0,
                "bounds": [-74.0, 40.5, -66.5, 47.6],
                "minzoom": 0,
                "maxzoom": 14,
                "crs": "EPSG:3857",
                "units": "unitless",
                "rights": {
                    "access": "public",
                    "redistribution": "permitted",
                    "license": "Protomaps / OpenStreetMap ODbL-1.0",
                    "attribution": "© OpenStreetMap contributors; NOAA ENC (not for navigation)",
                    "display_warning": "Not for navigation.",
                },
                "parents": [
                    {"id": "basemap.nautical", "edition": "2026-12-14.1"},
                ],
            }
        ],
    }


def _minimal_numeric_grid_manifest() -> dict[str, Any]:
    return {
        "schema_version": 1,
        "manifest_id": "test-flood-grid",
        "edition": "2026-12-14.1",
        "published_at": "2026-12-14T19:15:00Z",
        "assets": [
            {
                "id": "flood.reach-test",
                "edition": "2026-12-14.1",
                "kind": "numeric_grid",
                "format": "int16-grid",
                "quantity": "reach",
                "delivery_mode": "hosted",
                "url": "https://maps.example.org/v1/maps/editions/flood.reach-test/2026-12-14.1/reach.bin",
                "sha256": "5f7a0c7221976a7cfa9ca7f60b95b5b75f384f2369ad302375e457c28d02bd1a",
                "size_bytes": 393216,
                "bounds": [-70.214095, 42.034171, -70.154509, 42.067774],
                "resolution": {"value": 31.25, "units": "ftUS"},
                "crs": "EPSG:2249",
                "grid": {
                    "width": 512,
                    "height": 384,
                    "cell_size": 31.25,
                    "origin_x": 1005485.78,
                    "origin_y": 2852356.57,
                    "scale": 0.02,
                    "offset": 0.0,
                    "dtype": "int16",
                    "byte_order": "little",
                },
                "vertical_datum": {
                    "datum": "NAVD88",
                    "epoch": "1988",
                    "units": "ft",
                    "positive": "up",
                },
                "units": "ft",
                "nodata": -32768,
                "rights": {
                    "access": "public",
                    "redistribution": "permitted",
                    "license": "CC0-1.0",
                    "attribution": "Town of Provincetown · USGS 3DEP · NOAA CUDEM",
                },
                "parents": [
                    {"id": "flood.reach", "edition": "2026-12-14.1"},
                ],
            }
        ],
    }


def _minimal_direct_imagery_manifest() -> dict[str, Any]:
    return {
        "schema_version": 1,
        "manifest_id": "test-direct-imagery",
        "edition": "2026-12-14.1",
        "published_at": "2026-12-14T19:15:00Z",
        "assets": [
            {
                "id": "imagery.aerial-test",
                "edition": "2026-12-14.1",
                "kind": "raster",
                "format": "xyz",
                "quantity": "imagery",
                "delivery_mode": "direct",
                "url": "https://tiles.arcgis.com/tiles/hGdibHYSPO59RG1h/arcgis/rest/services/orthos2023/MapServer/tile/{z}/{y}/{x}",
                "bounds": [-70.2585, 42.023, -70.1393, 42.0902],
                "minzoom": 14,
                "maxzoom": 17,
                "crs": "EPSG:3857",
                "units": "unitless",
                "rights": {
                    "access": "public",
                    "redistribution": "prohibited",
                    "license": "MassGIS public open data",
                    "attribution": "MassGIS Spring 2023 Statewide Orthoimagery",
                },
                "parents": [
                    {"id": "imagery.aerial", "edition": "2026-12-14.1"},
                ],
            }
        ],
    }


class SchemaAndParityTests(unittest.TestCase):
    def test_schema_is_valid_draft_2020_12(self) -> None:
        schema = load_schema(MANIFEST_SCHEMA_PATH)
        Draft202012Validator.check_schema(schema)
        self.assertEqual(schema["$schema"], "https://json-schema.org/draft/2020-12/schema")
        self.assertEqual(schema["properties"]["schema_version"]["const"], SCHEMA_VERSION)
        self.assertIs(schema["additionalProperties"], False)

    def test_private_regex_matches_catalog_checks_verbatim(self) -> None:
        self.assertEqual(PRIVATE.pattern, catalog_checks.PRIVATE.pattern)

    def test_additional_properties_rejected_at_every_level(self) -> None:
        cases: list[tuple[str, Any]] = [
            ("root", lambda m: m.__setitem__("extra_root", 1)),
            ("asset", lambda m: m["assets"][0].__setitem__("extra_asset", 1)),
            ("rights", lambda m: m["assets"][0]["rights"].__setitem__("extra_rights", "x")),
            ("parent", lambda m: m["assets"][0]["parents"][0].__setitem__("extra_parent", "x")),
            (
                "supersedes",
                lambda m: m.__setitem__(
                    "supersedes",
                    {"manifest_id": "old-manifest", "edition": "2026-12-13.1", "unexpected": True},
                ),
            ),
        ]
        for label, mutator in cases:
            with self.subTest(level=label):
                manifest = _minimal_hosted_vector_manifest()
                mutator(manifest)
                errors = validate_manifest(manifest, catalog_root=REPO_ROOT)
                self.assertTrue(
                    any("additionalProperties" in e for e in errors),
                    f"Expected additionalProperties error for {label}, got {errors}",
                )

        grid_cases: list[tuple[str, Any]] = [
            ("grid", lambda m: m["assets"][0]["grid"].__setitem__("extra_grid", 1)),
            (
                "vertical_datum",
                lambda m: m["assets"][0]["vertical_datum"].__setitem__("extra_vd", "x"),
            ),
            ("resolution", lambda m: m["assets"][0]["resolution"].__setitem__("extra_res", 1)),
        ]
        for label, mutator in grid_cases:
            with self.subTest(level=label):
                manifest = _minimal_numeric_grid_manifest()
                mutator(manifest)
                errors = validate_manifest(manifest, catalog_root=REPO_ROOT)
                self.assertTrue(
                    any("additionalProperties" in e for e in errors),
                    f"Expected additionalProperties error for {label}, got {errors}",
                )


class CheckedInExamplesTests(unittest.TestCase):
    VALID_EXAMPLES = (
        "vector-nautical.manifest.json",
        "raster-imagery.manifest.json",
        "raster-elevation.manifest.json",
        "numeric-grid-flood.manifest.json",
    )

    INVALID_FIXTURES = (
        ("invalid-bounds.manifest.json", "bounds"),
        ("missing-vertical-datum.manifest.json", "vertical_datum"),
        ("restricted-parent.manifest.json", "restricted"),
        ("hosted-prohibited-redistribution.manifest.json", "redistribution"),
        ("candidate-parent.manifest.json", "status='candidate'"),
        ("missing-hosted-checksum.manifest.json", "sha256"),
    )

    def test_all_valid_examples_pass(self) -> None:
        for filename in self.VALID_EXAMPLES:
            path = EXAMPLES_DIR / filename
            with self.subTest(example=filename):
                self.assertTrue(path.is_file(), f"Missing example {path}")
                errors = validate_manifest_file(path, catalog_root=REPO_ROOT)
                self.assertEqual(errors, [], f"Example {filename} failed: {errors}")

                loaded = load_manifest_file(path)
                assert_valid_manifest(loaded, catalog_root=REPO_ROOT)
                assets = list(iter_assets(loaded))
                self.assertGreaterEqual(len(assets), 1)
                first_id = assets[0]["id"]
                self.assertIs(get_asset(loaded, first_id), assets[0])
                self.assertIsNone(get_asset(loaded, "nonexistent.asset"))

                # Deterministic serialization round-trip
                serialized = serialize_manifest(loaded)
                self.assertEqual(json.loads(serialized), loaded)

    def test_all_invalid_fixtures_fail_with_expected_reason(self) -> None:
        for filename, expected_substring in self.INVALID_FIXTURES:
            path = INVALID_DIR / filename
            with self.subTest(fixture=filename):
                self.assertTrue(path.is_file(), f"Missing invalid fixture {path}")
                errors = validate_manifest_file(path, catalog_root=REPO_ROOT)
                self.assertTrue(errors, f"Expected {filename} to fail validation")
                joined = "\n".join(errors)
                self.assertIn(
                    expected_substring,
                    joined,
                    f"Fixture {filename} errors did not mention {expected_substring!r}:\n{joined}",
                )

    def test_assert_valid_manifest_raises_on_invalid(self) -> None:
        manifest = load_manifest_file(INVALID_DIR / "invalid-bounds.manifest.json")
        with self.assertRaises(ValueError) as ctx:
            assert_valid_manifest(manifest, catalog_root=REPO_ROOT)
        self.assertIn("Invalid map manifest", str(ctx.exception))


class BoundsAndNumericStrictnessTests(unittest.TestCase):
    def test_invalid_wgs84_bounds_variants(self) -> None:
        bad_bounds: list[tuple[str, Any]] = [
            ("west_equals_east", [-70.2, 42.0, -70.2, 42.1]),
            ("west_gt_east", [-70.1, 42.0, -70.2, 42.1]),
            ("south_equals_north", [-70.2, 42.05, -70.1, 42.05]),
            ("south_gt_north", [-70.2, 42.1, -70.1, 42.0]),
            ("west_under_min", [-181.0, 42.0, -70.1, 42.1]),
            ("east_over_max", [-70.2, 42.0, 180.5, 42.1]),
            ("south_under_min", [-70.2, -91.0, -70.1, 42.1]),
            ("north_over_max", [-70.2, 42.0, -70.1, 90.1]),
            ("wrong_arity_3", [-70.2, 42.0, -70.1]),
            ("wrong_arity_5", [-70.2, 42.0, -70.1, 42.1, 0.0]),
            ("bool_in_bounds", [False, 42.0, 10.0, 42.1]),
            ("nan_in_bounds", [float("nan"), 42.0, -70.1, 42.1]),
            ("inf_in_bounds", [-70.2, 42.0, float("inf"), 42.1]),
            ("neg_inf_in_bounds", [float("-inf"), 42.0, -70.1, 42.1]),
        ]
        for name, bounds in bad_bounds:
            with self.subTest(case=name):
                manifest = _minimal_hosted_vector_manifest()
                manifest["assets"][0]["bounds"] = bounds
                errors = validate_manifest(manifest, catalog_root=REPO_ROOT)
                self.assertTrue(errors, f"Expected bounds failure for {name}")

    def test_source_edition_invalid_coverage_bounds_rejected(self) -> None:
        manifest = _minimal_hosted_vector_manifest()
        manifest["assets"][0]["source_editions"] = [
            {
                "provider": "NOAA",
                "vintage": "2026-12",
                "coverage_bounds": [-70.0, 42.1, -71.0, 42.0],
            }
        ]
        errors = validate_manifest(manifest, catalog_root=REPO_ROOT)
        self.assertTrue(any("source_editions[0]: bounds" in e for e in errors), errors)

    def test_python_bool_as_int_rejected_across_numeric_fields(self) -> None:
        def mutate_and_check(base: dict[str, Any], mutator: Any, label: str) -> None:
            manifest = copy.deepcopy(base)
            mutator(manifest)
            errors = validate_manifest(manifest, catalog_root=REPO_ROOT)
            self.assertTrue(errors, f"Expected bool-as-numeric rejection for {label}")

        vec = _minimal_hosted_vector_manifest()
        mutate_and_check(vec, lambda m: m.__setitem__("schema_version", True), "schema_version")
        mutate_and_check(vec, lambda m: m["assets"][0].__setitem__("minzoom", False), "minzoom")
        mutate_and_check(vec, lambda m: m["assets"][0].__setitem__("maxzoom", True), "maxzoom")
        mutate_and_check(vec, lambda m: m["assets"][0].__setitem__("size_bytes", True), "size_bytes")
        mutate_and_check(vec, lambda m: m["assets"][0].__setitem__("tile_size", True), "tile_size")
        mutate_and_check(vec, lambda m: m["assets"][0].__setitem__("resolution", True), "resolution")
        mutate_and_check(
            vec,
            lambda m: m["assets"][0].__setitem__("resolution", {"value": True, "units": "m"}),
            "resolution.value",
        )
        mutate_and_check(vec, lambda m: m["assets"][0].__setitem__("nodata", True), "nodata")

        grid = _minimal_numeric_grid_manifest()
        for key in ("width", "height", "cell_size", "scale", "origin_x", "origin_y", "offset"):
            mutate_and_check(
                grid,
                lambda m, k=key: m["assets"][0]["grid"].__setitem__(k, True),
                f"grid.{key}",
            )
        mutate_and_check(
            grid,
            lambda m: m["assets"][0].__setitem__(
                "temporal",
                {
                    "issued_at": "2026-12-14T18:00:00Z",
                    "expires_at": "2026-12-15T18:00:00Z",
                    "native_step_seconds": True,
                },
            ),
            "temporal.native_step_seconds",
        )


class StrictLoaderAndDatesTests(unittest.TestCase):
    def test_duplicate_keys_and_non_finite_json_rejected_from_disk(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)

            dup = tmp_path / "dup.json"
            dup.write_text('{"schema_version": 1, "schema_version": 1}\n', encoding="utf-8")
            with self.assertRaises(ManifestLoadError):
                load_manifest_file(dup)
            errs = validate_manifest_file(dup, catalog_root=REPO_ROOT)
            self.assertTrue(any("Duplicate JSON object key" in e for e in errs), errs)

            nan_file = tmp_path / "nan.json"
            nan_file.write_text('{"schema_version": 1, "x": NaN}\n', encoding="utf-8")
            with self.assertRaises(ManifestLoadError):
                load_manifest_file(nan_file)
            errs = validate_manifest_file(nan_file, catalog_root=REPO_ROOT)
            self.assertTrue(any("Non-finite" in e for e in errs), errs)

            inf_file = tmp_path / "inf.json"
            inf_file.write_text('{"schema_version": 1, "x": Infinity}\n', encoding="utf-8")
            with self.assertRaises(ManifestLoadError):
                load_manifest_file(inf_file)

            nul_file = tmp_path / "nul.json"
            nul_file.write_bytes(b'{"schema_version": 1}\x00')
            with self.assertRaises(ManifestLoadError):
                load_manifest_file(nul_file)
            errs = validate_manifest_file(nul_file, catalog_root=REPO_ROOT)
            self.assertTrue(any("NUL byte" in e for e in errs), errs)

            bad_utf8 = tmp_path / "bad_utf8.json"
            bad_utf8.write_bytes(b"\xff\xfe{}")
            errs = validate_manifest_file(bad_utf8, catalog_root=REPO_ROOT)
            self.assertTrue(any("UTF-8" in e for e in errs), errs)

            list_root = tmp_path / "list.json"
            list_root.write_text("[]\n", encoding="utf-8")
            with self.assertRaises(ManifestLoadError):
                load_manifest_file(list_root)
            errs = validate_manifest_file(list_root, catalog_root=REPO_ROOT)
            self.assertTrue(any("JSON object" in e for e in errs), errs)

            target = tmp_path / "real.json"
            target.write_text(serialize_manifest(_minimal_hosted_vector_manifest()), encoding="utf-8")
            link = tmp_path / "link.json"
            os.symlink(target, link)
            with self.assertRaises(ManifestLoadError):
                load_manifest_file(link)
            errs = validate_manifest_file(link, catalog_root=REPO_ROOT)
            self.assertTrue(any("symlinks" in e for e in errs), errs)

            oversized = tmp_path / "oversized.json"
            oversized.write_bytes(b" " * (5 * 1024 * 1024 + 16))
            errs = validate_manifest_file(oversized, catalog_root=REPO_ROOT)
            self.assertTrue(any("exceeds limit" in e for e in errs), errs)

            small = tmp_path / "small.json"
            small.write_text('{"a": "0123456789"}', encoding="utf-8")
            with self.assertRaises(ManifestLoadError):
                load_json_strict(small, max_bytes=8)

    def test_invalid_calendar_dates_and_non_utc_timestamps(self) -> None:
        bad_editions = ("2026-02-30.1", "2026-13-01.1", "2025-02-29.1", "2026-00-10.1")
        for ed in bad_editions:
            with self.subTest(edition=ed):
                manifest = _minimal_hosted_vector_manifest()
                manifest["edition"] = ed
                errors = validate_manifest(manifest, catalog_root=REPO_ROOT)
                self.assertTrue(any("$.edition" in e for e in errors), errors)

                manifest2 = _minimal_hosted_vector_manifest()
                manifest2["assets"][0]["edition"] = ed
                errors2 = validate_manifest(manifest2, catalog_root=REPO_ROOT)
                self.assertTrue(any("$.assets[0].edition" in e for e in errors2), errors2)

        bad_timestamps = (
            "2026-02-31T00:00:00Z",
            "2026-12-14T19:15:00+00:00",
            "2026-12-14 19:15:00Z",
            "2026-12-14T19:15:00",
            "2026-12-14T25:00:00Z",
        )
        for ts in bad_timestamps:
            with self.subTest(published_at=ts):
                manifest = _minimal_hosted_vector_manifest()
                manifest["published_at"] = ts
                errors = validate_manifest(manifest, catalog_root=REPO_ROOT)
                self.assertTrue(any("published_at" in e for e in errors), errors)

        # Nanosecond fractional UTC Z timestamp is accepted
        manifest = _minimal_hosted_vector_manifest()
        manifest["published_at"] = "2026-12-14T19:15:00.123456789Z"
        self.assertEqual(validate_manifest(manifest, catalog_root=REPO_ROOT), [])


class VerticalDatumAndHeightTests(unittest.TestCase):
    def test_missing_vertical_datum_rejected_across_triggers(self) -> None:
        # 1. Explicit contains_elevation_or_depth=True
        m1 = _minimal_hosted_vector_manifest()
        m1["assets"][0]["contains_elevation_or_depth"] = True
        errs1 = validate_manifest(m1, catalog_root=REPO_ROOT)
        self.assertTrue(any("vertical_datum" in e for e in errs1), errs1)

        # 2. Terrarium format
        m2 = _minimal_hosted_vector_manifest()
        m2["assets"][0].update(
            {
                "kind": "raster",
                "format": "terrarium",
                "quantity": "shaded_relief",
                "units": "m",
                "nodata": -32768,
                "parents": [{"id": "terrain.topobathy", "edition": "2026-12-14.1"}],
            }
        )
        errs2 = validate_manifest(m2, catalog_root=REPO_ROOT)
        self.assertTrue(any("vertical_datum" in e for e in errs2), errs2)

        # 3. Numeric grid even without 'quantity' key
        m3 = _minimal_numeric_grid_manifest()
        del m3["assets"][0]["quantity"]
        del m3["assets"][0]["vertical_datum"]
        errs3 = validate_manifest(m3, catalog_root=REPO_ROOT)
        self.assertTrue(any("vertical_datum" in e for e in errs3), errs3)

        # 4. Parent with structured vertical + height keyword in asset id (without quantity)
        m4 = _minimal_hosted_vector_manifest()
        m4["assets"][0]["id"] = "basemap.nautical-shoals"
        del m4["assets"][0]["quantity"]
        errs4 = validate_manifest(m4, catalog_root=REPO_ROOT)
        self.assertTrue(any("vertical_datum" in e for e in errs4), errs4)

    def test_vertical_datum_unit_mismatch_and_contradiction_rejected(self) -> None:
        m = _minimal_numeric_grid_manifest()
        m["assets"][0]["units"] = "m"
        m["assets"][0]["vertical_datum"]["units"] = "ft"
        errors = validate_manifest(m, catalog_root=REPO_ROOT)
        self.assertTrue(any("vertical_datum.units" in e for e in errors), errors)

        m2 = _minimal_numeric_grid_manifest()
        m2["assets"][0]["contains_elevation_or_depth"] = False
        errors2 = validate_manifest(m2, catalog_root=REPO_ROOT)
        self.assertTrue(any("contains_elevation_or_depth" in e for e in errors2), errors2)

        m3 = _minimal_numeric_grid_manifest()
        m3["assets"][0]["vertical_datum"]["epoch"] = "unknown"
        errors3 = validate_manifest(m3, catalog_root=REPO_ROOT)
        self.assertTrue(any("vertical_datum.epoch" in e for e in errors3), errors3)

    def test_non_height_assets_may_omit_vertical_datum_and_vector_nodata(self) -> None:
        # Planimetric vector basemap without vertical_datum or nodata
        vec = _minimal_hosted_vector_manifest()
        self.assertNotIn("vertical_datum", vec["assets"][0])
        self.assertNotIn("nodata", vec["assets"][0])
        self.assertEqual(validate_manifest(vec, catalog_root=REPO_ROOT), [])

        # Direct imagery without vertical_datum
        img = _minimal_direct_imagery_manifest()
        self.assertEqual(validate_manifest(img, catalog_root=REPO_ROOT), [])

        # Non-height wind numeric grid referencing forecast.wind.gfs (spatial.vertical == 'none')
        wind_grid = {
            "schema_version": 1,
            "manifest_id": "test-wind-grid",
            "edition": "2026-12-15.1",
            "published_at": "2026-12-15T12:00:00Z",
            "assets": [
                {
                    "id": "forecast.wind-gfs-grid",
                    "edition": "2026-12-15.1",
                    "kind": "numeric_grid",
                    "format": "float32-grid",
                    "quantity": "wind",
                    "delivery_mode": "hosted",
                    "url": "https://maps.example.org/v1/maps/editions/forecast.wind-gfs-grid/2026-12-15.1/wind.bin",
                    "sha256": EMPTY_SHA256,
                    "size_bytes": 0,
                    "bounds": [-74.0, 40.5, -66.5, 47.6],
                    "resolution": {"degrees": 0.25},
                    "crs": "EPSG:4326",
                    "grid": {
                        "width": 30,
                        "height": 28,
                        "cell_size": 0.25,
                        "origin_x": -74.0,
                        "origin_y": 47.6,
                        "scale": 1.0,
                        "offset": 0.0,
                        "dtype": "float32",
                        "byte_order": "little",
                    },
                    "units": "kt",
                    "nodata": None,
                    "rights": {
                        "access": "public",
                        "redistribution": "permitted",
                        "license": "U.S. Government Public Domain",
                        "attribution": "NOAA NCEP GFS 0.25 deg",
                    },
                    "parents": [
                        {"id": "forecast.wind.gfs", "edition": "2026-12-15.1"},
                    ],
                }
            ],
        }
        self.assertEqual(validate_manifest(wind_grid, catalog_root=REPO_ROOT), [])

    def test_missing_nodata_rejected_on_grid_and_height_raster(self) -> None:
        m = _minimal_numeric_grid_manifest()
        del m["assets"][0]["nodata"]
        errs = validate_manifest(m, catalog_root=REPO_ROOT)
        self.assertTrue(any("nodata" in e for e in errs), errs)

        m2 = load_manifest_file(EXAMPLES_DIR / "raster-elevation.manifest.json")
        del m2["assets"][0]["nodata"]
        errs2 = validate_manifest(m2, catalog_root=REPO_ROOT)
        self.assertTrue(any("nodata" in e for e in errs2), errs2)


class CatalogParentPolicyTests(unittest.TestCase):
    def test_restricted_candidate_excluded_reference_only_parents_rejected(self) -> None:
        forbidden_parents = [
            ("terrain.bathymetry-survey", "2026-12-14.1", "restricted"),
            ("terrain.bathymetry-edited", "2026-12-14.1", "restricted"),
            ("coast.eelgrass-survey", "2026-12-14.1", "restricted"),
            ("infrastructure.asset-registry", "2026-12-14.1", "restricted"),
            ("operations.asset-status", "2026-12-14.1", "restricted"),
            ("chart.archive", "2026-12-14.1", "status='candidate'"),
            ("weather.observed-harbor", "2026-12-15.1", "status='candidate'"),
            ("harbor.mooring-evidence", "2026-12-14.0", "status='excluded'"),
            ("property.structures-2025", "2026-12-14.1", "status='excluded'"),
            ("basemap.street", "2026-12-14.1", "reference-only"),
            ("nonexistent.record", "2026-12-14.1", "not found"),
            ("basemap.nautical", "2099-01-01.1", "not found"),
        ]
        for parent_id, parent_ed, expected in forbidden_parents:
            with self.subTest(parent=f"{parent_id}@{parent_ed}"):
                manifest = _minimal_hosted_vector_manifest()
                manifest["assets"][0]["parents"] = [{"id": parent_id, "edition": parent_ed}]
                errors = validate_manifest(manifest, catalog_root=REPO_ROOT)
                joined = "\n".join(errors)
                self.assertTrue(errors, f"Expected parent {parent_id}@{parent_ed} to fail")
                self.assertIn(expected, joined, f"Expected {expected!r} in:\n{joined}")

    def test_prohibited_redistribution_hosted_and_direct_laundering(self) -> None:
        for parent_id in ("imagery.aerial", "imagery.satellite"):
            with self.subTest(hosted_parent=parent_id):
                manifest = _minimal_hosted_vector_manifest()
                manifest["assets"][0].update(
                    {
                        "kind": "raster",
                        "format": "pmtiles",
                        "quantity": "imagery",
                        "parents": [{"id": parent_id, "edition": "2026-12-14.1"}],
                    }
                )
                errors = validate_manifest(manifest, catalog_root=REPO_ROOT)
                self.assertTrue(
                    any("redistribution='prohibited'" in e for e in errors),
                    errors,
                )

            with self.subTest(direct_laundering=parent_id):
                manifest = _minimal_direct_imagery_manifest()
                manifest["assets"][0]["parents"] = [{"id": parent_id, "edition": "2026-12-14.1"}]
                manifest["assets"][0]["rights"]["redistribution"] = "permitted"
                errors = validate_manifest(manifest, catalog_root=REPO_ROOT)
                self.assertTrue(
                    any("must declare rights.redistribution == 'prohibited'" in e for e in errors),
                    errors,
                )

    def test_synthetic_parent_propagation(self) -> None:
        manifest = _minimal_hosted_vector_manifest()
        manifest["assets"][0]["parents"] = [{"id": "demo.wind-field", "edition": "2026-12-14.1"}]
        del manifest["assets"][0]["rights"]["display_warning"]

        errors = validate_manifest(manifest, catalog_root=REPO_ROOT)
        self.assertTrue(any("must set synthetic: true" in e for e in errors), errors)
        self.assertTrue(any("display_warning" in e for e in errors), errors)

        manifest["assets"][0]["synthetic"] = True
        manifest["assets"][0]["rights"]["display_warning"] = "Synthetic simulation fixture only."
        self.assertEqual(validate_manifest(manifest, catalog_root=REPO_ROOT), [])

    def test_duplicate_parents_and_catalog_root_fallback_behavior(self) -> None:
        manifest = _minimal_hosted_vector_manifest()
        manifest["assets"][0]["parents"] = [
            {"id": "basemap.nautical", "edition": "2026-12-14.1"},
            {"id": "basemap.nautical", "edition": "2026-12-14.1"},
        ]
        errors = validate_manifest(manifest, catalog_root=REPO_ROOT)
        self.assertTrue(any("duplicate parent" in e for e in errors), errors)

        # Explicit missing catalog_root MUST fail and never fall back silently
        with tempfile.TemporaryDirectory() as tmp:
            missing_dir = Path(tmp) / "does-not-exist"
            errors_missing = validate_manifest(
                _minimal_hosted_vector_manifest(), catalog_root=missing_dir
            )
            self.assertTrue(
                any("Catalog root is not a directory" in e for e in errors_missing),
                errors_missing,
            )

            empty_dir = Path(tmp) / "empty-dir"
            empty_dir.mkdir()
            errors_empty = validate_manifest(
                _minimal_hosted_vector_manifest(), catalog_root=empty_dir
            )
            self.assertTrue(
                any("neither products/ nor releases/v1/index.json" in e for e in errors_empty),
                errors_empty,
            )

            # Minimal release-only bundle with releases/v1/index.json works via fallback
            release_only = Path(tmp) / "release-only"
            (release_only / "releases" / "v1").mkdir(parents=True)
            (release_only / "releases" / "v1" / "index.json").write_text(
                (REPO_ROOT / "releases" / "v1" / "index.json").read_text(encoding="utf-8"),
                encoding="utf-8",
            )
            records = load_catalog_records(release_only)
            self.assertIn(("basemap.nautical", "2026-12-14.1"), records)
            self.assertEqual(
                validate_manifest(_minimal_hosted_vector_manifest(), catalog_root=release_only),
                [],
            )
            self.assertEqual(find_catalog_root(release_only), release_only.resolve())


class UrlDeliveryAndPrivacyTests(unittest.TestCase):
    def test_hosted_url_and_checksum_constraints(self) -> None:
        bad_urls = [
            "https://maps.example.org/v1/{z}/{x}/{y}.pbf",
            "https://maps.example.org/v1/candidate/basemap.pmtiles",
            "https://maps.example.org/v1/candidates/basemap.pmtiles",
            "https://maps.example.org/v1/map-candidates/basemap.pmtiles",
            "https://maps.example.org/v1/restricted/basemap.pmtiles",
            "https://maps.example.org/v1/MAP-RESTRICTED/basemap.pmtiles",
            "https://maps.example.org/v1/%72estricted/basemap.pmtiles",
        ]
        for url in bad_urls:
            with self.subTest(url=url):
                manifest = _minimal_hosted_vector_manifest()
                manifest["assets"][0]["url"] = url
                errors = validate_manifest(manifest, catalog_root=REPO_ROOT)
                self.assertTrue(errors, f"Expected hosted URL rejection for {url}")

        # Bad sha256 / negative size_bytes
        m_sha = _minimal_hosted_vector_manifest()
        m_sha["assets"][0]["sha256"] = EMPTY_SHA256.upper()
        self.assertTrue(validate_manifest(m_sha, catalog_root=REPO_ROOT))

        m_size = _minimal_hosted_vector_manifest()
        m_size["assets"][0]["size_bytes"] = -1
        self.assertTrue(validate_manifest(m_size, catalog_root=REPO_ROOT))

    def test_direct_tile_template_variants(self) -> None:
        valid_templates = [
            "https://tiles.example.org/tiles/{z}/{x}/{y}.png",
            "https://tiles.example.org/tiles/{z}/{y}/{x}.jpg",
            "https://tiles.example.org/tiles/{z}/{x}/{-y}.png",
            "https://{s}.tiles.example.org/tiles/{z}/{x}/{y}{r}.png",
            "https://tiles.example.org/tiles/{z}/{x}/{y}@{ratio}x.png",
        ]
        for tpl in valid_templates:
            with self.subTest(valid_url=tpl):
                manifest = _minimal_direct_imagery_manifest()
                manifest["assets"][0]["url"] = tpl
                self.assertEqual(validate_manifest(manifest, catalog_root=REPO_ROOT), [])

        invalid_templates = [
            "https://tiles.example.org/tiles/{z}/{ty}/{tx}.png",
            "https://tiles.example.org/tiles/{z}/{x}.png",
            "https://tiles.example.org/tiles/static.png",
            "https://tiles.example.org/tiles/{z}/{x}/{y}/{unknown}.png",
            "https://tiles.example.org/tiles/{z}/{x}/{y/{r}}.png",
        ]
        for tpl in invalid_templates:
            with self.subTest(invalid_url=tpl):
                manifest = _minimal_direct_imagery_manifest()
                manifest["assets"][0]["url"] = tpl
                errors = validate_manifest(manifest, catalog_root=REPO_ROOT)
                self.assertTrue(errors, f"Expected template rejection for {tpl}")

    def test_unsafe_and_private_urls_rejected(self) -> None:
        unsafe_urls = [
            "http://maps.example.org/v1/tile.pmtiles",
            "https://localhost/v1/tile.pmtiles",
            "https://127.0.0.1/v1/tile.pmtiles",
            "https://192.168.1.50/v1/tile.pmtiles",
            "https://10.0.0.12/v1/tile.pmtiles",
            "https://172.16.4.2/v1/tile.pmtiles",
            "https://[::1]/v1/tile.pmtiles",
            "https://service.local/v1/tile.pmtiles",
            "https://service.internal/v1/tile.pmtiles",
            "https://service.lan/v1/tile.pmtiles",
            "https://intranet/v1/tile.pmtiles",
            "https://user:pass@maps.example.org/v1/tile.pmtiles",
            "https://maps.example.org/v1/../secret/tile.pmtiles",
            "https://maps.example.org/v1/%2e%2e/secret/tile.pmtiles",
            "https://maps.example.org/v1/%252e%252e/secret/tile.pmtiles",
            "https://maps.example.org/v1\\tile.pmtiles",
        ]
        for url in unsafe_urls:
            with self.subTest(unsafe_url=url):
                manifest = _minimal_hosted_vector_manifest()
                manifest["assets"][0]["url"] = url
                errors = validate_manifest(manifest, catalog_root=REPO_ROOT)
                self.assertTrue(errors, f"Expected unsafe URL rejection for {url}")

        # Also enforced on rights.terms_url and source_editions[].url
        m_terms = _minimal_hosted_vector_manifest()
        m_terms["assets"][0]["rights"]["terms_url"] = "https://maps.example.org/%2e%2e/terms"
        self.assertTrue(validate_manifest(m_terms, catalog_root=REPO_ROOT))

        m_src = _minimal_hosted_vector_manifest()
        m_src["assets"][0]["source_editions"] = [
            {"provider": "NOAA", "vintage": "2026", "url": "https://172.16.0.1/enc.zip"}
        ]
        self.assertTrue(validate_manifest(m_src, catalog_root=REPO_ROOT))

    def test_private_leakage_rejected_and_redacted(self) -> None:
        # Dynamically assemble secrets/PII so no literal bad tokens exist in source.
        secret_samples = [
            ("local_path", "/" + "Users" + "/alice/private-bathy.pmtiles"),
            ("email", "person" + "@" + "example-town.org"),
            ("ssn", "123" + "-45-" + "6789"),
            ("gh_token", "ghp_" + "A1B2C3D4E5F6G7H8I9J0K1L2"),
            ("api_key", "api_key=" + "superSecretToken999"),
            ("pem", "-----BEGIN " + "RSA PRIVATE KEY-----"),
        ]
        for label, token in secret_samples:
            with self.subTest(leak=label):
                manifest = _minimal_hosted_vector_manifest()
                manifest["notes"] = f"leaked {token}"
                errors = validate_manifest(manifest, catalog_root=REPO_ROOT)
                self.assertTrue(errors, f"Expected privacy rejection for {label}")
                for err in errors:
                    self.assertNotIn(
                        token,
                        err,
                        f"Privacy error leaked raw {label} value: {err}",
                    )

                with tempfile.TemporaryDirectory() as tmp:
                    f = Path(tmp) / f"{label}.manifest.json"
                    f.write_text(serialize_manifest(manifest), encoding="utf-8")
                    file_errors = validate_manifest_file(f, catalog_root=REPO_ROOT)
                    self.assertTrue(file_errors)
                    for err in file_errors:
                        self.assertNotIn(token, err)

        # PII field names in rights.fields
        for pii_field in ("owner" + "_name", "mailing_address", "mail_addr", "owner"):
            with self.subTest(pii_field=pii_field):
                manifest = _minimal_hosted_vector_manifest()
                manifest["assets"][0]["rights"]["fields"] = ["STRUCT_ID", pii_field]
                errors = validate_manifest(manifest, catalog_root=REPO_ROOT)
                self.assertTrue(errors, f"Expected PII field rejection for {pii_field}")


class CrsGridZoomTemporalTests(unittest.TestCase):
    def test_crs_validation(self) -> None:
        for code in ("EPSG:4326", "EPSG:3857", "EPSG:2249", "EPSG:26986"):
            with self.subTest(valid_crs=code):
                manifest = _minimal_hosted_vector_manifest()
                manifest["assets"][0]["crs"] = code
                self.assertEqual(validate_manifest(manifest, catalog_root=REPO_ROOT), [])

        for bad_code in ("EPSG:999999", "EPSG:5703", "WGS84", "CRS:84"):
            with self.subTest(invalid_crs=bad_code):
                manifest = _minimal_hosted_vector_manifest()
                manifest["assets"][0]["crs"] = bad_code
                errors = validate_manifest(manifest, catalog_root=REPO_ROOT)
                self.assertTrue(any("crs" in e for e in errors), errors)

        # Also validated on working_crs
        m_work = _minimal_hosted_vector_manifest()
        m_work["assets"][0]["working_crs"] = "EPSG:5703"
        errors_work = validate_manifest(m_work, catalog_root=REPO_ROOT)
        self.assertTrue(any("working_crs" in e for e in errors_work), errors_work)

    def test_ids_kind_format_and_zoom_rules(self) -> None:
        # Duplicate asset IDs
        m_dup = _minimal_hosted_vector_manifest()
        m_dup["assets"].append(copy.deepcopy(m_dup["assets"][0]))
        errs_dup = validate_manifest(m_dup, catalog_root=REPO_ROOT)
        self.assertTrue(any("duplicate asset id" in e for e in errs_dup), errs_dup)

        # '..' in manifest_id and asset.id
        m_dot = _minimal_hosted_vector_manifest()
        m_dot["manifest_id"] = "bad..manifest"
        self.assertTrue(any("manifest_id" in e for e in validate_manifest(m_dot, catalog_root=REPO_ROOT)))

        m_adot = _minimal_hosted_vector_manifest()
        m_adot["assets"][0]["id"] = "bad..asset"
        self.assertTrue(any("assets[0].id" in e for e in validate_manifest(m_adot, catalog_root=REPO_ROOT)))

        # Kind/format incompatibility
        m_fmt = _minimal_hosted_vector_manifest()
        m_fmt["assets"][0]["format"] = "int16-grid"
        errs_fmt = validate_manifest(m_fmt, catalog_root=REPO_ROOT)
        self.assertTrue(any("incompatible with kind" in e for e in errs_fmt), errs_fmt)

        # Zoom errors
        m_zoom = _minimal_hosted_vector_manifest()
        m_zoom["assets"][0]["minzoom"] = 14
        m_zoom["assets"][0]["maxzoom"] = 10
        errs_zoom = validate_manifest(m_zoom, catalog_root=REPO_ROOT)
        self.assertTrue(any("zoom" in e for e in errs_zoom), errs_zoom)

        m_one_zoom = _minimal_numeric_grid_manifest()
        m_one_zoom["assets"][0]["minzoom"] = 0
        errs_one = validate_manifest(m_one_zoom, catalog_root=REPO_ROOT)
        self.assertTrue(any("specified together" in e for e in errs_one), errs_one)

    def test_numeric_grid_invariants(self) -> None:
        # dtype mismatch vs format
        m1 = _minimal_numeric_grid_manifest()
        m1["assets"][0]["grid"]["dtype"] = "float32"
        errs1 = validate_manifest(m1, catalog_root=REPO_ROOT)
        self.assertTrue(any("requires dtype 'int16'" in e for e in errs1), errs1)

        # multi-byte dtype forbids byte_order='none'
        m2 = _minimal_numeric_grid_manifest()
        m2["assets"][0]["grid"]["byte_order"] = "none"
        errs2 = validate_manifest(m2, catalog_root=REPO_ROOT)
        self.assertTrue(any("cannot use byte_order 'none'" in e for e in errs2), errs2)

        # uint8-grid allows byte_order='none' and nodata=255
        m3 = _minimal_numeric_grid_manifest()
        m3["assets"][0]["format"] = "uint8-grid"
        m3["assets"][0]["grid"]["dtype"] = "uint8"
        m3["assets"][0]["grid"]["byte_order"] = "none"
        m3["assets"][0]["nodata"] = 255
        self.assertEqual(validate_manifest(m3, catalog_root=REPO_ROOT), [])

        # Out-of-range integer nodata rejected
        m4 = _minimal_numeric_grid_manifest()
        m4["assets"][0]["nodata"] = 40000
        errs4 = validate_manifest(m4, catalog_root=REPO_ROOT)
        self.assertTrue(any("[-32768, 32767]" in e for e in errs4), errs4)

        # Non-integer float nodata for int16 rejected
        m5 = _minimal_numeric_grid_manifest()
        m5["assets"][0]["nodata"] = -32768.5
        errs5 = validate_manifest(m5, catalog_root=REPO_ROOT)
        self.assertTrue(any("integer nodata" in e for e in errs5), errs5)

        # 2-element cell_size valid; combining with cell_size_y rejected
        m6 = _minimal_numeric_grid_manifest()
        m6["assets"][0]["grid"]["cell_size"] = [31.25, 31.25]
        self.assertEqual(validate_manifest(m6, catalog_root=REPO_ROOT), [])
        m6["assets"][0]["grid"]["cell_size_y"] = 31.25
        errs6 = validate_manifest(m6, catalog_root=REPO_ROOT)
        self.assertTrue(any("cell_size_y" in e for e in errs6), errs6)

    def test_temporal_invariants(self) -> None:
        m = _minimal_hosted_vector_manifest()
        m["assets"][0]["temporal"] = {
            "run_id": "20261214T12Z",
            "run_time": "2026-12-14T12:00:00Z",
            "issued_at": "2026-12-14T13:00:00Z",
            "expires_at": "2026-12-15T13:00:00Z",
            "valid_from": "2026-12-14T12:00:00Z",
            "valid_to": "2026-12-14T18:00:00Z",
            "valid_times": ["2026-12-14T12:00:00Z", "2026-12-14T15:00:00Z", "2026-12-14T18:00:00Z"],
            "native_step_seconds": 10800,
        }
        self.assertEqual(validate_manifest(m, catalog_root=REPO_ROOT), [])

        # expires_at <= issued_at
        m_exp = copy.deepcopy(m)
        m_exp["assets"][0]["temporal"]["expires_at"] = "2026-12-14T13:00:00Z"
        self.assertTrue(
            any("expires_at" in e for e in validate_manifest(m_exp, catalog_root=REPO_ROOT))
        )

        # valid_from > valid_to
        m_vf = copy.deepcopy(m)
        m_vf["assets"][0]["temporal"]["valid_from"] = "2026-12-14T20:00:00Z"
        self.assertTrue(
            any("valid_from" in e for e in validate_manifest(m_vf, catalog_root=REPO_ROOT))
        )

        # non-increasing valid_times
        m_vt = copy.deepcopy(m)
        m_vt["assets"][0]["temporal"]["valid_times"] = [
            "2026-12-14T12:00:00Z",
            "2026-12-14T12:00:00Z",
        ]
        self.assertTrue(
            any("strictly increasing" in e for e in validate_manifest(m_vt, catalog_root=REPO_ROOT))
        )


class CliSubprocessTests(unittest.TestCase):
    def _run_cli(self, *args: str, cwd: Path = REPO_ROOT) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, "-B", "-m", "maps.validate", *args],
            cwd=str(cwd),
            capture_output=True,
            text=True,
            check=False,
        )

    def test_cli_valid_examples_exit_0_human_and_json(self) -> None:
        paths = [str(EXAMPLES_DIR / name) for name in CheckedInExamplesTests.VALID_EXAMPLES]
        proc = self._run_cli(*paths)
        self.assertEqual(proc.returncode, 0, f"stderr={proc.stderr}\nstdout={proc.stdout}")
        for name in CheckedInExamplesTests.VALID_EXAMPLES:
            self.assertIn(name, proc.stdout)
            self.assertIn("OK:", proc.stdout)

        proc_json = self._run_cli("--catalog-root", str(REPO_ROOT), "--json", *paths)
        self.assertEqual(proc_json.returncode, 0, proc_json.stderr)
        payload = json.loads(proc_json.stdout)
        self.assertTrue(payload["valid"])
        self.assertEqual(len(payload["results"]), len(paths))
        self.assertTrue(all(item["valid"] and item["errors"] == [] for item in payload["results"]))

    def test_cli_invalid_fixtures_exit_1(self) -> None:
        for filename, expected_substring in CheckedInExamplesTests.INVALID_FIXTURES:
            path = str(INVALID_DIR / filename)
            with self.subTest(fixture=filename):
                proc = self._run_cli(path)
                self.assertEqual(proc.returncode, 1)
                self.assertIn("INVALID:", proc.stderr)
                self.assertIn(expected_substring, proc.stderr)

                proc_json = self._run_cli("--json", path)
                self.assertEqual(proc_json.returncode, 1)
                payload = json.loads(proc_json.stdout)
                self.assertFalse(payload["valid"])
                self.assertEqual(len(payload["results"]), 1)
                self.assertTrue(payload["results"][0]["errors"])

    def test_cli_bad_args_exit_2(self) -> None:
        proc = self._run_cli()
        self.assertEqual(proc.returncode, 2)

        proc2 = self._run_cli("--nonexistent-flag")
        self.assertEqual(proc2.returncode, 2)


class PreservationAndPrivacySelfCheckTests(unittest.TestCase):
    def test_docs_and_examples_contain_no_private_content(self) -> None:
        scan_files = [
            REPO_ROOT / "docs" / "maps" / "manifests.md",
            REPO_ROOT / "maps" / "schema" / "v1" / "manifest.schema.json",
            *sorted(EXAMPLES_DIR.rglob("*.json")),
            *sorted(EXAMPLES_DIR.rglob("*.md")),
        ]
        for path in scan_files:
            with self.subTest(path=str(path.relative_to(REPO_ROOT))):
                text = path.read_text(encoding="utf-8")
                self.assertNotIn("\0", text)
                self.assertIsNone(
                    PRIVATE.search(text),
                    f"PRIVATE regex matched {path.relative_to(REPO_ROOT)}",
                )

    def test_frozen_v1_parent_records_intact(self) -> None:
        release_index = json.loads(
            (REPO_ROOT / "releases" / "v1" / "index.json").read_text(encoding="utf-8")
        )
        v1_by_key = {(r["id"], r["edition"]): r for r in release_index["records"]}
        live_records = load_catalog_records(REPO_ROOT)
        for key, frozen_rec in v1_by_key.items():
            self.assertIn(key, live_records, f"Frozen V1 record missing: {key}")
            self.assertEqual(
                live_records[key],
                frozen_rec,
                f"Frozen V1 record altered: {key}",
            )


class RemediationRegressionTests(unittest.TestCase):
    """Targeted regression tests for all 11 Iteration 2 hardening items."""

    def _run_cli(self, *args: str, cwd: Path = REPO_ROOT) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, "-B", "-m", "maps.validate", *args],
            cwd=str(cwd),
            capture_output=True,
            text=True,
            check=False,
        )

    def test_item1_ironclad_privacy_redaction_dict_file_and_cli(self) -> None:
        secret = "ProbeSecret" + "Leak777"
        payload = "tok" + "en='" + secret + '\' "quoted"'

        # In-memory dict: manifest_id, crs, unexpected root/asset keys, direct template, nested child
        cases: list[tuple[str, dict[str, Any]]] = []

        m_id = _minimal_hosted_vector_manifest()
        m_id["manifest_id"] = payload
        cases.append(("manifest_id", m_id))

        m_crs = _minimal_hosted_vector_manifest()
        m_crs["assets"][0]["crs"] = payload
        cases.append(("crs", m_crs))

        m_root_key = _minimal_hosted_vector_manifest()
        m_root_key[payload] = {"nested": "api" + "_key=" + secret + "Child"}
        cases.append(("root_unexpected_key", m_root_key))

        m_asset_key = _minimal_hosted_vector_manifest()
        m_asset_key["assets"][0][payload] = 1
        cases.append(("asset_unexpected_key", m_asset_key))

        m_tpl = _minimal_direct_imagery_manifest()
        m_tpl["assets"][0]["url"] = (
            "https://tiles.example.org/tiles/{z}/{x}/{y}/{" + payload + "}.png"
        )
        cases.append(("direct_tile_template", m_tpl))

        m_pct_tpl = _minimal_direct_imagery_manifest()
        m_pct_tpl["assets"][0]["url"] = (
            "https://tiles.example.org/tiles/{z}/{x}/{y}/{"
            + "tok"
            + "en%3D'"
            + secret
            + "'\"q\"}.png"
        )
        cases.append(("percent_encoded_direct_tile_template", m_pct_tpl))

        for label, manifest in cases:
            with self.subTest(dict_case=label):
                errs = validate_manifest(manifest, catalog_root=REPO_ROOT)
                self.assertTrue(errs, f"Expected privacy error for {label}")
                for err in errs:
                    self.assertNotIn(secret, err, f"Secret leaked in {label}: {err}")

        # File & CLI (human stderr and --json stdout) with JSON Unicode \u003d escape and dup keys
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)

            # 1. Unicode-escaped secret in manifest_id
            p_id = tmp_path / "unicode_id.manifest.json"
            raw_id = json.dumps(m_id, ensure_ascii=True).replace("tok" + "en=", "tok" + "en\\u003d")
            p_id.write_text(raw_id, encoding="utf-8")

            # 2. Unicode-escaped secret as unexpected key
            p_key = tmp_path / "unicode_key.manifest.json"
            raw_key = json.dumps(m_root_key, ensure_ascii=True).replace(
                "tok" + "en=", "tok" + "en\\u003d"
            )
            p_key.write_text(raw_key, encoding="utf-8")

            # 3. Unicode-escaped secret as duplicate key
            p_dup = tmp_path / "unicode_dup.manifest.json"
            k_esc = "tok" + "en\\u003d'" + secret + '\' \\"q\\"'
            p_dup.write_text(
                '{"schema_version": 1, "' + k_esc + '": 1, "' + k_esc + '": 2}\n',
                encoding="utf-8",
            )

            # 4. Safe-charset duplicate key that matches PRIVATE (ghp_...)
            gh_secret = "ghp_" + "A1B2C3D4E5F6G7H8I9J0K1L2"
            p_gh = tmp_path / "unicode_gh_dup.manifest.json"
            gh_esc = "ghp\\u005f" + "A1B2C3D4E5F6G7H8I9J0K1L2"
            p_gh.write_text(
                '{"schema_version": 1, "' + gh_esc + '": 1, "' + gh_esc + '": 2}\n',
                encoding="utf-8",
            )

            for p, token in ((p_id, secret), (p_key, secret), (p_dup, secret), (p_gh, gh_secret)):
                with self.subTest(file_case=p.name):
                    file_errs = validate_manifest_file(p, catalog_root=REPO_ROOT)
                    self.assertTrue(file_errs)
                    for err in file_errs:
                        self.assertNotIn(token, err, f"Secret leaked in file validation: {err}")

                    proc = self._run_cli("--catalog-root", str(REPO_ROOT), str(p))
                    self.assertEqual(proc.returncode, 1)
                    self.assertNotIn(token, proc.stdout)
                    self.assertNotIn(token, proc.stderr)

                    proc_json = self._run_cli("--catalog-root", str(REPO_ROOT), "--json", str(p))
                    self.assertEqual(proc_json.returncode, 1)
                    self.assertNotIn(token, proc_json.stdout)
                    self.assertNotIn(token, proc_json.stderr)
                    parsed = json.loads(proc_json.stdout)
                    self.assertFalse(parsed["valid"])
                    self.assertTrue(parsed["results"][0]["errors"])

    def test_item2_malformed_bracket_urls_no_crash_and_port_validation(self) -> None:
        malformed_hosted = [
            "https://[bad/tile.pmtiles",
            "https://[bad]/v1/a.pmtiles",
            "https://[::1/tile.pmtiles",
            "https://maps.example.org]/a.pmtiles",
        ]
        for url in malformed_hosted:
            with self.subTest(malformed_url=url):
                manifest = _minimal_hosted_vector_manifest()
                manifest["assets"][0]["url"] = url
                errs = validate_manifest(manifest, catalog_root=REPO_ROOT)
                self.assertTrue(any("malformed URL" in e for e in errs), errs)

        # Direct malformed IPv6 tile URL also returns structured error without crashing
        m_direct = _minimal_direct_imagery_manifest()
        m_direct["assets"][0]["url"] = "https://[invalid/{z}/{x}/{y}.png"
        errs_direct = validate_manifest(m_direct, catalog_root=REPO_ROOT)
        self.assertTrue(any("malformed URL" in e for e in errs_direct), errs_direct)

        # CLI --json emits valid JSON on stdout and exits 1 (no traceback crash)
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "malformed_url.manifest.json"
            m = _minimal_hosted_vector_manifest()
            m["assets"][0]["url"] = "https://[bad/tile.pmtiles"
            p.write_text(serialize_manifest(m), encoding="utf-8")
            proc = self._run_cli("--catalog-root", str(REPO_ROOT), "--json", str(p))
            self.assertEqual(proc.returncode, 1)
            self.assertEqual(proc.stderr, "")
            payload = json.loads(proc.stdout)
            self.assertFalse(payload["valid"])
            self.assertTrue(any("malformed URL" in e for e in payload["results"][0]["errors"]))

        # Invalid & out-of-range ports rejected; valid ports accepted
        for bad_port_url in (
            "https://maps.example.org:abc/v1/a.pmtiles",
            "https://maps.example.org:notaport/v1/a.pmtiles",
            "https://maps.example.org:99999/v1/a.pmtiles",
            "https://maps.example.org:0/v1/a.pmtiles",
        ):
            with self.subTest(bad_port_url=bad_port_url):
                manifest = _minimal_hosted_vector_manifest()
                manifest["assets"][0]["url"] = bad_port_url
                errs = validate_manifest(manifest, catalog_root=REPO_ROOT)
                self.assertTrue(any("port" in e for e in errs), errs)

        for ok_port_url in (
            "https://maps.example.org:443/v1/a.pmtiles",
            "https://maps.example.org:8443/v1/a.pmtiles",
        ):
            with self.subTest(ok_port_url=ok_port_url):
                manifest = _minimal_hosted_vector_manifest()
                manifest["assets"][0]["url"] = ok_port_url
                self.assertEqual(validate_manifest(manifest, catalog_root=REPO_ROOT), [])

    def test_item3_url_ssrf_ipv6_dns_control_chars_and_multi_encoding(self) -> None:
        rejected_hosted_urls = [
            "https://sub.localhost/v1/a.pmtiles",
            "https://foo.localhost./v1/a.pmtiles",
            "https://0177.0.0.1/v1/a.pmtiles",
            "https://0x7f.0x0.0x0.0x1/v1/a.pmtiles",
            "https://0x7f.1/v1/a.pmtiles",
            "https://172.16.1/v1/a.pmtiles",
            "https://169.254.43518/v1/a.pmtiles",
            "https://0.0/v1/a.pmtiles",
            "https://[::ffff:0:127.0.0.1]/v1/a.pmtiles",
            "https://[::ffff:127.0.0.1]/v1/a.pmtiles",
            "https://[64:ff9b::127.0.0.1]/v1/a.pmtiles",
            "https://[64:ff9b:1::10.0.0.1]/v1/a.pmtiles",
            "https://.example.org/v1/a.pmtiles",
            "https://maps..example.org/v1/a.pmtiles",
            "https://maps.example.org../v1/a.pmtiles",
            "https://-maps.example.org/v1/a.pmtiles",
            "https://maps.example.org/v1/\x7fa.pmtiles",
            "https://maps.example.org/v1/\x01a.pmtiles",
            "https://maps.example.org/v1/%2525252e%2525252e/secret.pmtiles",
            "https://maps.example.org/v1/%25252563andidate/a.pmtiles",
            "https://maps.example.org/v1/%25252572estricted/a.pmtiles",
            "https://maps.example.org/v1/%" + "25" * 18 + "2e/a.pmtiles",
            "https://map-candidates.t3.storageapi.dev/v1/a.pmtiles",
            "https://map-restricted.t3.storageapi.dev/v1/a.pmtiles",
        ]
        for url in rejected_hosted_urls:
            with self.subTest(url=url):
                manifest = _minimal_hosted_vector_manifest()
                manifest["assets"][0]["url"] = url
                errs = validate_manifest(manifest, catalog_root=REPO_ROOT)
                self.assertTrue(errs, f"Expected URL rejection for {url!r}")

        # .localhost also blocked on rights.terms_url and source_editions[].url
        m_terms = _minimal_hosted_vector_manifest()
        m_terms["assets"][0]["rights"]["terms_url"] = "https://sub.localhost/terms"
        self.assertTrue(validate_manifest(m_terms, catalog_root=REPO_ROOT))

        m_src = _minimal_hosted_vector_manifest()
        m_src["assets"][0]["source_editions"] = [
            {"provider": "NOAA", "vintage": "2026", "url": "https://foo.localhost./enc.zip"}
        ]
        self.assertTrue(validate_manifest(m_src, catalog_root=REPO_ROOT))

        # Percent-encoded unknown template token in direct XYZ URL rejected
        m_enc_tok = _minimal_direct_imagery_manifest()
        m_enc_tok["assets"][0]["url"] = (
            "https://tiles.example.org/tiles/{z}/{x}/{y}/%7Bfoo%7D.png"
        )
        errs_enc_tok = validate_manifest(m_enc_tok, catalog_root=REPO_ROOT)
        self.assertTrue(any("unsupported tile template" in e for e in errs_enc_tok), errs_enc_tok)

        # {s} subdomain allowed on valid public domain, rejected on .localhost or as TLD
        m_s_bad_tld = _minimal_direct_imagery_manifest()
        m_s_bad_tld["assets"][0]["url"] = "https://tiles.example.{s}/tiles/{z}/{x}/{y}.png"
        self.assertTrue(validate_manifest(m_s_bad_tld, catalog_root=REPO_ROOT))

        m_s_local = _minimal_direct_imagery_manifest()
        m_s_local["assets"][0]["url"] = "https://{s}.localhost/tiles/{z}/{x}/{y}.png"
        self.assertTrue(validate_manifest(m_s_local, catalog_root=REPO_ROOT))

    def test_item4_vertical_datum_normalization_and_contradiction_hardening(self) -> None:
        # Case/hyphen/whitespace/'flood' quantity evasion on vector & raster without vertical_datum
        evasive_quantities = (
            "Elevation",
            "DEPTH",
            " elevation ",
            "water-level",
            "wave-height",
            "flood-reach",
            "flood-depth",
            "Topobathy",
            "flood",
        )
        for qty in evasive_quantities:
            with self.subTest(vector_qty=qty):
                m = _minimal_hosted_vector_manifest()
                m["assets"][0]["id"] = "custom.layer-a"
                m["assets"][0]["quantity"] = qty
                errs = validate_manifest(m, catalog_root=REPO_ROOT)
                self.assertTrue(any("vertical_datum" in e for e in errs), errs)

        # Raster with quantity="Elevation" and units="meters" requires BOTH vertical_datum & nodata
        m_rast = _minimal_hosted_vector_manifest()
        m_rast["assets"][0].update(
            {
                "id": "terrain.layer1",
                "kind": "raster",
                "format": "pmtiles",
                "quantity": "Elevation",
                "units": "meters",
                "parents": [{"id": "terrain.topobathy", "edition": "2026-12-14.1"}],
            }
        )
        errs_rast = validate_manifest(m_rast, catalog_root=REPO_ROOT)
        self.assertTrue(any("vertical_datum" in e for e in errs_rast), errs_rast)
        self.assertTrue(any("nodata" in e for e in errs_rast), errs_rast)

        # Leading/trailing whitespace in units & quantity rejected, and unit alias mismatch caught
        m_ws = _minimal_numeric_grid_manifest()
        m_ws["assets"][0]["units"] = "m "
        m_ws["assets"][0]["vertical_datum"]["units"] = "ft"
        errs_ws = validate_manifest(m_ws, catalog_root=REPO_ROOT)
        self.assertTrue(any("leading or trailing whitespace" in e for e in errs_ws), errs_ws)
        self.assertTrue(any("vertical_datum.units" in e for e in errs_ws), errs_ws)

        m_alias_mismatch = _minimal_numeric_grid_manifest()
        m_alias_mismatch["assets"][0]["units"] = "meters"
        m_alias_mismatch["assets"][0]["vertical_datum"]["units"] = "ft"
        errs_alias = validate_manifest(m_alias_mismatch, catalog_root=REPO_ROOT)
        self.assertTrue(any("vertical_datum.units" in e for e in errs_alias), errs_alias)

        m_alias_ok = _minimal_numeric_grid_manifest()
        m_alias_ok["assets"][0]["units"] = "meters"
        m_alias_ok["assets"][0]["vertical_datum"]["units"] = "m"
        self.assertEqual(validate_manifest(m_alias_ok, catalog_root=REPO_ROOT), [])

        # Closed contains_elevation_or_depth: false bypass on height numeric_grid
        for qty in (None, "flood", "Elevation"):
            with self.subTest(flood_grid_qty=qty):
                m_bypass = _minimal_numeric_grid_manifest()
                if qty is None:
                    del m_bypass["assets"][0]["quantity"]
                else:
                    m_bypass["assets"][0]["quantity"] = qty
                del m_bypass["assets"][0]["vertical_datum"]
                m_bypass["assets"][0]["contains_elevation_or_depth"] = False
                errs_bypass = validate_manifest(m_bypass, catalog_root=REPO_ROOT)
                self.assertTrue(
                    any("contains_elevation_or_depth" in e for e in errs_bypass), errs_bypass
                )
                self.assertTrue(any("vertical_datum" in e for e in errs_bypass), errs_bypass)

        # Non-height forecast.wind.gfs numeric_grid STILL PASSES with contains_elevation_or_depth=False
        wind_grid = _minimal_numeric_grid_manifest()
        wind_grid["assets"][0].update(
            {
                "id": "forecast.wind-gfs-grid",
                "format": "float32-grid",
                "quantity": "wind",
                "contains_elevation_or_depth": False,
                "units": "kt",
                "nodata": None,
                "crs": "EPSG:4326",
                "parents": [{"id": "forecast.wind.gfs", "edition": "2026-12-15.1"}],
            }
        )
        wind_grid["assets"][0]["grid"]["dtype"] = "float32"
        del wind_grid["assets"][0]["vertical_datum"]
        self.assertEqual(validate_manifest(wind_grid, catalog_root=REPO_ROOT), [])

        # Imagery with contains_elevation_or_depth=False STILL PASSES
        img = _minimal_direct_imagery_manifest()
        img["assets"][0]["contains_elevation_or_depth"] = False
        self.assertEqual(validate_manifest(img, catalog_root=REPO_ROOT), [])

    def test_item5_large_integers_and_deep_nesting_no_crash(self) -> None:
        huge = 10**400

        # In-memory 10**400 across bounds, resolution, grid fields, and vector/grid nodata
        m_bounds = _minimal_hosted_vector_manifest()
        m_bounds["assets"][0]["bounds"] = [huge, 42.0, -70.1, 42.1]
        errs_bounds = validate_manifest(m_bounds, catalog_root=REPO_ROOT)
        self.assertTrue(any("IEEE-754" in e for e in errs_bounds), errs_bounds)

        m_vec_nodata = _minimal_hosted_vector_manifest()
        m_vec_nodata["assets"][0]["nodata"] = huge
        errs_nodata = validate_manifest(m_vec_nodata, catalog_root=REPO_ROOT)
        self.assertTrue(any("IEEE-754" in e for e in errs_nodata), errs_nodata)

        m_grid = _minimal_numeric_grid_manifest()
        m_grid["assets"][0]["grid"]["origin_x"] = huge
        m_grid["assets"][0]["nodata"] = huge
        errs_grid = validate_manifest(m_grid, catalog_root=REPO_ROOT)
        self.assertTrue(any("IEEE-754" in e for e in errs_grid), errs_grid)

        # In-memory deeply nested dict (1500 levels) does not raise RecursionError
        nested: dict[str, Any] = {"leaf": 1}
        for _ in range(1500):
            nested = {"a": nested}
        errs_nested = validate_manifest(nested, catalog_root=REPO_ROOT)
        self.assertTrue(errs_nested)

        # On-disk 10**400, 5001-digit integer, and 1500-deep JSON files do not crash API or CLI --json
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)

            p_huge = tmp_path / "huge.manifest.json"
            p_huge.write_text(json.dumps(m_bounds), encoding="utf-8")

            p_5001 = tmp_path / "digits5001.manifest.json"
            p_5001.write_text('{"schema_version": ' + "9" * 5001 + "}\n", encoding="utf-8")

            p_deep = tmp_path / "deep1500.manifest.json"
            p_deep.write_text('{"a":' * 1500 + "1" + "}" * 1500 + "\n", encoding="utf-8")

            for p in (p_huge, p_5001, p_deep):
                with self.subTest(file=p.name):
                    errs = validate_manifest_file(p, catalog_root=REPO_ROOT)
                    self.assertTrue(errs)
                    proc = self._run_cli("--catalog-root", str(REPO_ROOT), "--json", str(p))
                    self.assertEqual(proc.returncode, 1)
                    self.assertEqual(proc.stderr, "")
                    payload = json.loads(proc.stdout)
                    self.assertFalse(payload["valid"])
                    self.assertTrue(payload["results"][0]["errors"])

    def test_item6_trailing_newline_rejected_on_all_ids_editions_and_hashes(self) -> None:
        mutations: list[tuple[str, Any, Any]] = [
            ("manifest_id", _minimal_hosted_vector_manifest, lambda m: m.__setitem__("manifest_id", "test-vector-basemap\n")),
            ("asset.id", _minimal_hosted_vector_manifest, lambda m: m["assets"][0].__setitem__("id", "basemap.test-layer\n")),
            (
                "supersedes.manifest_id",
                _minimal_hosted_vector_manifest,
                lambda m: m.__setitem__(
                    "supersedes", {"manifest_id": "old-manifest\n", "edition": "2026-12-13.1"}
                ),
            ),
            (
                "supersedes.edition",
                _minimal_hosted_vector_manifest,
                lambda m: m.__setitem__(
                    "supersedes", {"manifest_id": "old-manifest", "edition": "2026-12-13.1\n"}
                ),
            ),
            (
                "supersedes.sha256",
                _minimal_hosted_vector_manifest,
                lambda m: m.__setitem__(
                    "supersedes",
                    {
                        "manifest_id": "old-manifest",
                        "edition": "2026-12-13.1",
                        "sha256": EMPTY_SHA256 + "\n",
                    },
                ),
            ),
            (
                "direct.sha256",
                _minimal_direct_imagery_manifest,
                lambda m: m["assets"][0].__setitem__("sha256", EMPTY_SHA256 + "\n"),
            ),
            (
                "parent.id",
                _minimal_hosted_vector_manifest,
                lambda m: m["assets"][0]["parents"][0].__setitem__("id", "basemap.nautical\n"),
            ),
            (
                "parent.edition",
                _minimal_hosted_vector_manifest,
                lambda m: m["assets"][0]["parents"][0].__setitem__("edition", "2026-12-14.1\n"),
            ),
            (
                "unicode_digits_edition",
                _minimal_hosted_vector_manifest,
                lambda m: m.__setitem__(
                    "edition", "\u0662\u0660\u0662\u0666-\u0661\u0662-\u0661\u0664.\u0661"
                ),
            ),
        ]
        for label, factory, mutator in mutations:
            with self.subTest(field=label):
                manifest = factory()
                mutator(manifest)
                errs = validate_manifest(manifest, catalog_root=REPO_ROOT)
                self.assertTrue(errs, f"Expected trailing newline rejection for {label}")

    def test_item7_m6_json_numeric_grid_allows_byte_order_none(self) -> None:
        m_json = _minimal_numeric_grid_manifest()
        m_json["assets"][0].update(
            {
                "id": "forecast.wind-gfs-json",
                "format": "json",
                "encoding": "json",
                "quantity": "wind",
                "units": "kt",
                "nodata": None,
                "crs": "EPSG:4326",
                "url": "https://maps.example.org/v1/maps/editions/forecast.wind-gfs-json/2026-12-15.1/wind.json",
                "parents": [{"id": "forecast.wind.gfs", "edition": "2026-12-15.1"}],
            }
        )
        m_json["assets"][0]["grid"].update({"dtype": "float32", "byte_order": "none"})
        del m_json["assets"][0]["vertical_datum"]
        self.assertEqual(validate_manifest(m_json, catalog_root=REPO_ROOT), [])

        # Binary float32-grid still forbids byte_order='none'
        m_bin = copy.deepcopy(m_json)
        m_bin["assets"][0]["format"] = "float32-grid"
        m_bin["assets"][0]["encoding"] = "raw-binary"
        errs_bin = validate_manifest(m_bin, catalog_root=REPO_ROOT)
        self.assertTrue(any("cannot use byte_order 'none'" in e for e in errs_bin), errs_bin)

    def test_item8_empty_and_whitespace_catalog_root_rejected(self) -> None:
        for bad_root in ("", "   "):
            with self.subTest(catalog_root=bad_root):
                with self.assertRaises(ManifestLoadError):
                    load_catalog_records(bad_root)

                errs = validate_manifest(_minimal_hosted_vector_manifest(), catalog_root=bad_root)
                self.assertTrue(any("cannot be empty" in e for e in errs), errs)

                errs_file = validate_manifest_file(
                    EXAMPLES_DIR / "vector-nautical.manifest.json", catalog_root=bad_root
                )
                self.assertTrue(any("cannot be empty" in e for e in errs_file), errs_file)

                proc = self._run_cli(
                    "--catalog-root",
                    bad_root,
                    str(EXAMPLES_DIR / "vector-nautical.manifest.json"),
                    cwd=REPO_ROOT,
                )
                self.assertEqual(proc.returncode, 1)

    def test_item9_direct_redistribution_conditional_and_unknown_parents(self) -> None:
        base_rec = load_catalog_records(REPO_ROOT)[("imagery.aerial", "2026-12-14.1")]
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            rec_dir = root / "products" / "test" / "records" / "imagery.cond"
            rec_dir.mkdir(parents=True)
            cond_rec = copy.deepcopy(base_rec)
            cond_rec["id"] = "imagery.cond"
            cond_rec["rights"]["redistribution"] = "conditional"
            (rec_dir / "2026-12-14.1.json").write_text(json.dumps(cond_rec), encoding="utf-8")

            unk_dir = root / "products" / "test" / "records" / "imagery.unk"
            unk_dir.mkdir(parents=True)
            unk_rec = copy.deepcopy(base_rec)
            unk_rec["id"] = "imagery.unk"
            unk_rec["rights"]["redistribution"] = "unknown"
            (unk_dir / "2026-12-14.1.json").write_text(json.dumps(unk_rec), encoding="utf-8")

            # Conditional parent: direct cannot launder to 'permitted', but 'conditional'/'prohibited' ok
            m_cond_bad = _minimal_direct_imagery_manifest()
            m_cond_bad["assets"][0]["parents"] = [{"id": "imagery.cond", "edition": "2026-12-14.1"}]
            m_cond_bad["assets"][0]["rights"]["redistribution"] = "permitted"
            errs_bad = validate_manifest(m_cond_bad, catalog_root=root)
            self.assertTrue(any("cannot declare rights.redistribution == 'permitted'" in e for e in errs_bad), errs_bad)

            for allowed in ("conditional", "prohibited"):
                m_ok = copy.deepcopy(m_cond_bad)
                m_ok["assets"][0]["rights"]["redistribution"] = allowed
                self.assertEqual(validate_manifest(m_ok, catalog_root=root), [])

            # Unknown parent redistribution: rejected regardless of asset redistribution value
            for asset_redist in ("permitted", "conditional", "prohibited"):
                m_unk = _minimal_direct_imagery_manifest()
                m_unk["assets"][0]["parents"] = [{"id": "imagery.unk", "edition": "2026-12-14.1"}]
                m_unk["assets"][0]["rights"]["redistribution"] = asset_redist
                errs_unk = validate_manifest(m_unk, catalog_root=root)
                self.assertTrue(any("unresolved rights.redistribution" in e for e in errs_unk), errs_unk)

    def test_item10_pii_fields_parity_with_deep_privacy(self) -> None:
        added_pii_fields = (
            "mooring_holder",
            "vessel_owner",
            "licensee",
            "permittee",
            "applicant_name",
            "issued_to",
            "holder",
            "OWNER1",
            "OWN_ADDR",
            "OWN_CO",
            "OWN_CITY",
            "MAIL_ZIP",
        )
        for field_name in added_pii_fields:
            with self.subTest(field=field_name):
                m = _minimal_hosted_vector_manifest()
                m["assets"][0]["rights"]["fields"] = ["STRUCT_ID", field_name]
                errs = validate_manifest(m, catalog_root=REPO_ROOT)
                self.assertTrue(any("prohibited personal/owner field" in e for e in errs), errs)

    def test_item11_polish_duplicates_tile_size_resolution_and_synthetic(self) -> None:
        # 1. releases/v1/index.json fallback rejects duplicate (id, edition)
        with tempfile.TemporaryDirectory() as tmp:
            release_only = Path(tmp) / "release-dup"
            (release_only / "releases" / "v1").mkdir(parents=True)
            rec_restricted = copy.deepcopy(
                load_catalog_records(REPO_ROOT)[("basemap.nautical", "2026-12-14.1")]
            )
            rec_restricted["rights"]["access"] = "restricted"
            rec_public = copy.deepcopy(
                load_catalog_records(REPO_ROOT)[("basemap.nautical", "2026-12-14.1")]
            )
            (release_only / "releases" / "v1" / "index.json").write_text(
                json.dumps({"records": [rec_restricted, rec_public]}),
                encoding="utf-8",
            )
            with self.assertRaises(ManifestLoadError) as ctx:
                load_catalog_records(release_only)
            self.assertIn("duplicate catalog record", str(ctx.exception))

        # 2. Float tile_size rejected
        for float_ts in (256.0, 512.0):
            with self.subTest(tile_size=float_ts):
                m_ts = _minimal_hosted_vector_manifest()
                m_ts["assets"][0]["tile_size"] = float_ts
                errs_ts = validate_manifest(m_ts, catalog_root=REPO_ROOT)
                self.assertTrue(any("tile_size" in e for e in errs_ts), errs_ts)

        # 3. Placeholder or whitespace resolution.units rejected
        for bad_res_units in ("unknown", "TBD", " m "):
            with self.subTest(resolution_units=bad_res_units):
                m_res = _minimal_hosted_vector_manifest()
                m_res["assets"][0]["resolution"] = {"value": 10, "units": bad_res_units}
                errs_res = validate_manifest(m_res, catalog_root=REPO_ROOT)
                self.assertTrue(any("resolution.units" in e for e in errs_res), errs_res)

        # 4. Self-declared synthetic: true requires non-empty known rights.display_warning
        m_syn = _minimal_hosted_vector_manifest()
        m_syn["assets"][0]["synthetic"] = True
        del m_syn["assets"][0]["rights"]["display_warning"]
        errs_syn = validate_manifest(m_syn, catalog_root=REPO_ROOT)
        self.assertTrue(any("display_warning" in e for e in errs_syn), errs_syn)

        m_syn["assets"][0]["rights"]["display_warning"] = "Synthetic illustrative layer only."
        self.assertEqual(validate_manifest(m_syn, catalog_root=REPO_ROOT), [])


class Iteration3HardeningTests(unittest.TestCase):
    """Comprehensive regression tests for all 8 Iteration 3 surgical hardening items."""

    def _run_cli(self, *args: str, cwd: Path = REPO_ROOT) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, "-B", "-m", "maps.validate", *args],
            cwd=str(cwd),
            capture_output=True,
            text=True,
            check=False,
        )

    def test_h1_oversized_epsg_digits_no_crash(self) -> None:
        huge_epsg = "EPSG:" + "9" * 5001
        for field in ("crs", "working_crs"):
            with self.subTest(field=field):
                m = _minimal_hosted_vector_manifest()
                m["assets"][0][field] = huge_epsg
                errs = validate_manifest(m, catalog_root=REPO_ROOT)
                self.assertTrue(any("unknown EPSG code" in e for e in errs), errs)
                for err in errs:
                    self.assertNotIn("9" * 100, err)

        # 10-digit EPSG also rejected cleanly
        m_10 = _minimal_hosted_vector_manifest()
        m_10["assets"][0]["crs"] = "EPSG:9999999999"
        errs_10 = validate_manifest(m_10, catalog_root=REPO_ROOT)
        self.assertTrue(any("unknown EPSG code" in e for e in errs_10), errs_10)

        # CLI --json returns exit 1 + valid JSON stdout + empty stderr
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "epsg5001.manifest.json"
            m_cli = _minimal_hosted_vector_manifest()
            m_cli["assets"][0]["crs"] = huge_epsg
            p.write_text(serialize_manifest(m_cli), encoding="utf-8")
            proc = self._run_cli("--catalog-root", str(REPO_ROOT), "--json", str(p))
            self.assertEqual(proc.returncode, 1)
            self.assertEqual(proc.stderr, "")
            payload = json.loads(proc.stdout)
            self.assertFalse(payload["valid"])
            self.assertTrue(
                any("unknown EPSG code" in e for e in payload["results"][0]["errors"]),
                payload,
            )

    def test_h2_ipv4_ipv6_global_unicast_and_trailing_dot_ip(self) -> None:
        rejected_ip_urls = [
            "https://[::127.0.0.1]/v1/a.pmtiles",
            "https://[::169.254.169.254]/v1/a.pmtiles",
            "https://[::10.0.0.1]/v1/a.pmtiles",
            "https://[fec0::1]/v1/a.pmtiles",
            "https://[1000::1]/v1/a.pmtiles",
            "https://[ff01::1]/v1/a.pmtiles",
            "https://[ff02::1]/v1/a.pmtiles",
            "https://[ff0e::1]/v1/a.pmtiles",
            "https://224.0.0.1/v1/a.pmtiles",
            "https://224.0.0.251/v1/a.pmtiles",
            "https://239.255.255.250/v1/a.pmtiles",
            "https://8.8.8.8./v1/a.pmtiles",
            "https://[2002:e000:0001::1]/v1/a.pmtiles",
        ]
        for url in rejected_ip_urls:
            with self.subTest(rejected_ip=url):
                m = _minimal_hosted_vector_manifest()
                m["assets"][0]["url"] = url
                errs = validate_manifest(m, catalog_root=REPO_ROOT)
                self.assertTrue(errs, f"Expected non-global/malformed IP rejection for {url}")

        # Also rejected in rights.terms_url and source_editions[].url
        m_terms = _minimal_hosted_vector_manifest()
        m_terms["assets"][0]["rights"]["terms_url"] = "https://[::169.254.169.254]/terms"
        self.assertTrue(validate_manifest(m_terms, catalog_root=REPO_ROOT))

        m_src = _minimal_hosted_vector_manifest()
        m_src["assets"][0]["source_editions"] = [
            {"provider": "NOAA", "vintage": "2026", "url": "https://224.0.0.1/enc.zip"}
        ]
        self.assertTrue(validate_manifest(m_src, catalog_root=REPO_ROOT))

        # Valid global unicast IPv4, IPv6, and trailing-dot FQDN remain accepted
        for ok_url in (
            "https://8.8.8.8/v1/a.pmtiles",
            "https://[2001:4860:4860::8888]/v1/a.pmtiles",
            "https://maps.example.org./v1/a.pmtiles",
        ):
            with self.subTest(valid_url=ok_url):
                m_ok = _minimal_hosted_vector_manifest()
                m_ok["assets"][0]["url"] = ok_url
                self.assertEqual(validate_manifest(m_ok, catalog_root=REPO_ROOT), [])

    def test_h3_decoded_controls_universal_buckets_empty_port_and_fragment_templates(self) -> None:
        # 1. Raw C1 and percent-decoded ASCII/C1 control characters rejected everywhere
        control_urls = [
            "https://maps.example.org/v1/restricted%00/a.pmtiles",
            "https://maps.example.org/v1/map-restricted%00/a.pmtiles",
            "https://maps.example.org/v1/restricted%2500/a.pmtiles",
            "https://maps.example.org/v1/candidate%0a/a.pmtiles",
            "https://maps.example.org/v1/%2e%2e%00/a.pmtiles",
            "https://maps.example.org/v1/a.pmtiles%0d%0aSet-Cookie:evil=1",
            "https://maps.example.org/v1/a.pmtiles%7f",
            "https://maps.example.org/v1/a.pmtiles?x=%00",
            "https://maps.example.org/v1/\x80a.pmtiles",
            "https://maps.example.org/v1/\x9ba.pmtiles",
            "https://maps.example.org/v1/%c2%80a.pmtiles",
            "https://maps.example.org/v1/%c2%9ba.pmtiles",
        ]
        for url in control_urls:
            with self.subTest(control_url=url):
                m = _minimal_hosted_vector_manifest()
                m["assets"][0]["url"] = url
                errs = validate_manifest(m, catalog_root=REPO_ROOT)
                self.assertTrue(errs, f"Expected control-char rejection for {url!r}")

        # Control chars also rejected on direct XYZ, rights.terms_url, source_editions[].url
        m_dir_crlf = _minimal_direct_imagery_manifest()
        m_dir_crlf["assets"][0]["url"] = (
            "https://tiles.example.org/tiles/{z}/{x}/{y}.png%0d%0aSet-Cookie:x"
        )
        self.assertTrue(validate_manifest(m_dir_crlf, catalog_root=REPO_ROOT))

        m_terms_crlf = _minimal_hosted_vector_manifest()
        m_terms_crlf["assets"][0]["rights"]["terms_url"] = (
            "https://maps.example.org/terms%0d%0aInjected:1"
        )
        self.assertTrue(validate_manifest(m_terms_crlf, catalog_root=REPO_ROOT))

        m_src_nul = _minimal_hosted_vector_manifest()
        m_src_nul["assets"][0]["source_editions"] = [
            {"provider": "NOAA", "vintage": "2026", "url": "https://maps.example.org/enc%00.zip"}
        ]
        self.assertTrue(validate_manifest(m_src_nul, catalog_root=REPO_ROOT))

        # Legitimate %20 space in URL path remains accepted
        m_pct20 = _minimal_hosted_vector_manifest()
        m_pct20["assets"][0]["url"] = "https://maps.example.org/v1/Cape%20Cod.pmtiles"
        self.assertEqual(validate_manifest(m_pct20, catalog_root=REPO_ROOT), [])

        # 2. Town bucket isolation (map-candidates / map-restricted) enforced on ALL URLs
        bucket_urls = [
            "https://map-restricted.t3.storageapi.dev/secret.pmtiles",
            "https://map-candidates.t3.storageapi.dev/draft.pmtiles",
            "https://maps.example.org/v1/maps/map-restricted/secret.pmtiles",
            "https://maps.example.org/v1/maps/map-candidates/draft.pmtiles",
            "https://maps.example.org/v1/maps/%6dap-restricted/secret.pmtiles",
        ]
        for url in bucket_urls:
            with self.subTest(direct_bucket_url=url):
                m_dir = _minimal_hosted_vector_manifest()
                m_dir["assets"][0]["delivery_mode"] = "direct"
                m_dir["assets"][0]["url"] = url
                self.assertTrue(validate_manifest(m_dir, catalog_root=REPO_ROOT))

            with self.subTest(terms_bucket_url=url):
                m_t = _minimal_hosted_vector_manifest()
                m_t["assets"][0]["rights"]["terms_url"] = url
                self.assertTrue(validate_manifest(m_t, catalog_root=REPO_ROOT))

            with self.subTest(source_bucket_url=url):
                m_s = _minimal_hosted_vector_manifest()
                m_s["assets"][0]["source_editions"] = [
                    {"provider": "Town", "vintage": "2026", "url": url}
                ]
                self.assertTrue(validate_manifest(m_s, catalog_root=REPO_ROOT))

        m_dir_xyz_bucket = _minimal_direct_imagery_manifest()
        m_dir_xyz_bucket["assets"][0]["url"] = (
            "https://map-restricted.t3.storageapi.dev/{z}/{x}/{y}.png"
        )
        self.assertTrue(validate_manifest(m_dir_xyz_bucket, catalog_root=REPO_ROOT))

        # 3. Empty port colon rejected
        for empty_port_url in (
            "https://maps.example.org:/v1/a.pmtiles",
            "https://[2001:4860:4860::8888]:/v1/a.pmtiles",
        ):
            with self.subTest(empty_port=empty_port_url):
                m_ep = _minimal_hosted_vector_manifest()
                m_ep["assets"][0]["url"] = empty_port_url
                errs_ep = validate_manifest(m_ep, catalog_root=REPO_ROOT)
                self.assertTrue(any("empty port" in e for e in errs_ep), errs_ep)

        # 4. Direct tile templates must appear before #fragment
        for frag_tpl in (
            "https://tiles.example.org/static.png#{z}/{x}/{y}",
            "https://tiles.example.org/tiles/{z}/{x}.png#{y}",
        ):
            with self.subTest(fragment_tpl=frag_tpl):
                m_frag = _minimal_direct_imagery_manifest()
                m_frag["assets"][0]["url"] = frag_tpl
                errs_frag = validate_manifest(m_frag, catalog_root=REPO_ROOT)
                self.assertTrue(errs_frag, f"Expected fragment template rejection for {frag_tpl}")

        m_frag_ok = _minimal_direct_imagery_manifest()
        m_frag_ok["assets"][0]["url"] = "https://tiles.example.org/tiles/{z}/{x}/{y}.png#v1"
        self.assertEqual(validate_manifest(m_frag_ok, catalog_root=REPO_ROOT), [])

    def test_h4_oserror_permission_error_and_overlong_filename_handled(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)

            # 1. Overlong filename (>255 bytes -> ENAMETOOLONG)
            long_path = tmp_path / ("a" * 300 + ".manifest.json")
            with self.assertRaises(ManifestLoadError) as ctx_long:
                load_manifest_file(long_path)
            self.assertNotIn(str(tmp_path), str(ctx_long.exception))

            errs_long = validate_manifest_file(long_path, catalog_root=REPO_ROOT)
            self.assertTrue(errs_long)
            for err in errs_long:
                self.assertNotIn(str(tmp_path), err)

            proc_long = self._run_cli("--catalog-root", str(REPO_ROOT), "--json", str(long_path))
            self.assertEqual(proc_long.returncode, 1)
            self.assertEqual(proc_long.stderr, "")
            payload_long = json.loads(proc_long.stdout)
            self.assertFalse(payload_long["valid"])
            self.assertTrue(payload_long["results"][0]["errors"])

            # 2. chmod 000 manifest file & catalog record file (skipped only if root)
            if os.geteuid() != 0:
                unreadable = tmp_path / "unreadable.manifest.json"
                unreadable.write_text(
                    serialize_manifest(_minimal_hosted_vector_manifest()), encoding="utf-8"
                )
                unreadable.chmod(0o000)
                try:
                    with self.assertRaises(ManifestLoadError) as ctx_perm:
                        load_manifest_file(unreadable)
                    self.assertNotIn(str(tmp_path), str(ctx_perm.exception))

                    errs_perm = validate_manifest_file(unreadable, catalog_root=REPO_ROOT)
                    self.assertTrue(errs_perm)
                    for err in errs_perm:
                        self.assertNotIn(str(tmp_path), err)

                    proc_perm = self._run_cli(
                        "--catalog-root", str(REPO_ROOT), "--json", str(unreadable)
                    )
                    self.assertEqual(proc_perm.returncode, 1)
                    self.assertEqual(proc_perm.stderr, "")
                    payload_perm = json.loads(proc_perm.stdout)
                    self.assertFalse(payload_perm["valid"])
                    self.assertTrue(payload_perm["results"][0]["errors"])
                finally:
                    unreadable.chmod(0o600)

                bad_cat = tmp_path / "bad_catalog"
                rec_dir = bad_cat / "products" / "test" / "records" / "basemap.nautical"
                rec_dir.mkdir(parents=True)
                rec_file = rec_dir / "2026-12-14.1.json"
                rec_file.write_text(
                    (
                        REPO_ROOT / "products" / "chart" / "records" / "basemap.nautical" / "2026-12-14.1.json"
                    ).read_text(encoding="utf-8"),
                    encoding="utf-8",
                )
                rec_file.chmod(0o000)
                try:
                    with self.assertRaises(ManifestLoadError) as ctx_cat:
                        load_catalog_records(bad_cat)
                    self.assertNotIn(str(tmp_path), str(ctx_cat.exception))

                    errs_cat = validate_manifest(
                        _minimal_hosted_vector_manifest(), catalog_root=bad_cat
                    )
                    self.assertTrue(errs_cat)
                    for err in errs_cat:
                        self.assertNotIn(str(tmp_path), err)

                    ok_manifest = tmp_path / "ok.manifest.json"
                    ok_manifest.write_text(
                        serialize_manifest(_minimal_hosted_vector_manifest()), encoding="utf-8"
                    )
                    proc_cat = self._run_cli(
                        "--catalog-root", str(bad_cat), "--json", str(ok_manifest)
                    )
                    self.assertEqual(proc_cat.returncode, 1)
                    self.assertEqual(proc_cat.stderr, "")
                    payload_cat = json.loads(proc_cat.stdout)
                    self.assertFalse(payload_cat["valid"])
                    self.assertTrue(payload_cat["results"][0]["errors"])
                finally:
                    rec_file.chmod(0o600)

    def test_h5_credential_objects_nested_pct_and_no_jsonschema_instance_echo(self) -> None:
        secret = "ProbeSecret" + "Leak888"
        cases: list[tuple[str, dict[str, Any]]] = []

        def make_case(label: str, mutator: Any) -> None:
            m = _minimal_hosted_vector_manifest()
            mutator(m)
            cases.append((label, m))

        make_case(
            "plain_dict_token_squote",
            lambda m: m.__setitem__("manifest_id", {"tok" + "en": "'" + secret + "'"}),
        )
        make_case(
            "plain_dict_token_space",
            lambda m: m.__setitem__("manifest_id", {"tok" + "en": " " + secret}),
        )
        make_case(
            "plain_dict_password_squote",
            lambda m: m.__setitem__("manifest_id", {"pass" + "word": "'" + secret + "'"}),
        )
        make_case(
            "plain_dict_apikey_squote",
            lambda m: m.__setitem__("manifest_id", {"api" + "_key": "'" + secret + "'"}),
        )
        make_case(
            "nested_17x_pct_secret",
            lambda m: m.__setitem__("manifest_id", "tok" + "en" + "%25" * 17 + "3D" + secret),
        )
        make_case(
            "nested_17x_pct_secret_in_notes",
            lambda m: m.__setitem__("notes", "tok" + "en" + "%" + "25" * 17 + "3D" + secret),
        )
        make_case(
            "non_cred_dict_type_error",
            lambda m: m.__setitem__("manifest_id", {"arbitrary_key": secret}),
        )
        make_case(
            "pattern_error_no_echo",
            lambda m: m.__setitem__("manifest_id", "INVALID_" + secret),
        )
        make_case(
            "enum_error_no_echo",
            lambda m: m.__setitem__("status", "INVALID_" + secret),
        )

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            for label, manifest in cases:
                with self.subTest(case=label):
                    errs = validate_manifest(manifest, catalog_root=REPO_ROOT)
                    self.assertTrue(errs, f"Expected errors for {label}")
                    for err in errs:
                        self.assertNotIn(secret, err, f"Secret leaked in API for {label}: {err}")

                    p = tmp_path / f"{label}.manifest.json"
                    p.write_text(json.dumps(manifest), encoding="utf-8")

                    file_errs = validate_manifest_file(p, catalog_root=REPO_ROOT)
                    self.assertTrue(file_errs)
                    for err in file_errs:
                        self.assertNotIn(secret, err, f"Secret leaked in file for {label}: {err}")

                    proc_human = self._run_cli("--catalog-root", str(REPO_ROOT), str(p))
                    self.assertEqual(proc_human.returncode, 1)
                    self.assertNotIn(secret, proc_human.stdout)
                    self.assertNotIn(secret, proc_human.stderr)

                    proc_json = self._run_cli("--catalog-root", str(REPO_ROOT), "--json", str(p))
                    self.assertEqual(proc_json.returncode, 1)
                    self.assertEqual(proc_json.stderr, "")
                    self.assertNotIn(secret, proc_json.stdout)
                    parsed = json.loads(proc_json.stdout)
                    self.assertFalse(parsed["valid"])
                    self.assertTrue(parsed["results"][0]["errors"])

    def test_h6_pii_field_normalization_on_rights_fields_and_feature_id_field(self) -> None:
        pii_names = (
            "mooring-holder",
            "vessel-owner",
            "owner" + "-name",
            "own-addr",
            "mail-zip",
            "OWNER2",
            "OWN_STATE",
            "OWN_ZIP",
            "MAIL_ADDR1",
            "MAIL_ADDR2",
            "MAIL_CITY",
            "MAIL_STATE",
            "owner_address",
            "owner-address",
        )
        for col in pii_names:
            with self.subTest(rights_field=col):
                m = _minimal_hosted_vector_manifest()
                m["assets"][0]["rights"]["fields"] = ["STRUCT_ID", col]
                errs = validate_manifest(m, catalog_root=REPO_ROOT)
                self.assertTrue(any("prohibited personal/owner field" in e for e in errs), errs)

        for fid in (
            "OWNER1",
            "OWNER2",
            "OWN_ADDR",
            "MAIL_ADDR1",
            "mooring_holder",
            "mooring-holder",
            "vessel_owner",
            "licensee",
            "permittee",
            "applicant_name",
            "issued_to",
            "holder",
        ):
            with self.subTest(feature_id_field=fid):
                m = _minimal_hosted_vector_manifest()
                m["assets"][0]["feature_id_field"] = fid
                errs = validate_manifest(m, catalog_root=REPO_ROOT)
                self.assertTrue(any("feature_id_field" in e for e in errs), errs)

        # Public fields remain allowed in both rights.fields and feature_id_field
        m_ok = _minimal_hosted_vector_manifest()
        m_ok["assets"][0]["feature_id_field"] = "STRUCT_ID"
        m_ok["assets"][0]["rights"]["fields"] = ["STRUCT_ID", "AREA_SQ_FT", "LOC_ID", "DRVAL1", "OBJNAM"]
        self.assertEqual(validate_manifest(m_ok, catalog_root=REPO_ROOT), [])

    def test_h7_vertical_datum_ft_us_compound_quantities_raster_contradiction_and_grid_units(self) -> None:
        # 1. ft_us / ft-us / ft US / US_survey_ft / survey_feet match ftUS, fail m & ft
        for ftus_alias in ("ft_us", "ft-us", "ft US", "US_survey_ft", "survey_foot", "survey_feet"):
            with self.subTest(ftus_ok=ftus_alias):
                m_ok = _minimal_numeric_grid_manifest()
                m_ok["assets"][0]["units"] = ftus_alias
                m_ok["assets"][0]["vertical_datum"]["units"] = "ftUS"
                self.assertEqual(validate_manifest(m_ok, catalog_root=REPO_ROOT), [])

            for wrong_vd_unit in ("m", "ft"):
                with self.subTest(ftus_mismatch=ftus_alias, vd=wrong_vd_unit):
                    m_bad = _minimal_numeric_grid_manifest()
                    m_bad["assets"][0]["units"] = ftus_alias
                    m_bad["assets"][0]["vertical_datum"]["units"] = wrong_vd_unit
                    errs = validate_manifest(m_bad, catalog_root=REPO_ROOT)
                    self.assertTrue(any("vertical_datum.units" in e for e in errs), errs)

        # Non-canonical length units (cm, mm, km, in, yd, fathoms) caught against vertical_datum.units
        for other_len in ("cm", "centimeters", "mm", "km", "in", "inches", "yd", "yards", "fathom", "fathoms"):
            with self.subTest(non_canonical_len=other_len):
                m_len = _minimal_numeric_grid_manifest()
                m_len["assets"][0]["units"] = other_len
                m_len["assets"][0]["vertical_datum"]["units"] = "m"
                errs = validate_manifest(m_len, catalog_root=REPO_ROOT)
                self.assertTrue(any("vertical_datum.units" in e for e in errs), errs)

        # 2. Compound height quantities (including dot-separated) require vertical_datum
        for qty in ("water_depth", "water.level", "surface_elevation", "flood_depth", "wave_height", "coastal_inundation"):
            with self.subTest(compound_height_qty=qty):
                m_q = _minimal_hosted_vector_manifest()
                m_q["assets"][0]["quantity"] = qty
                errs = validate_manifest(m_q, catalog_root=REPO_ROOT)
                self.assertTrue(any("vertical_datum" in e for e in errs), errs)

        # Non-height quantities do NOT trigger height checks
        for non_height_qty in ("shaded_relief", "imagery", "basemap", "wind", "pressure", "wave_period", "wave_direction", "features"):
            with self.subTest(non_height_qty=non_height_qty):
                m_nh = _minimal_hosted_vector_manifest()
                m_nh["assets"][0]["quantity"] = non_height_qty
                self.assertEqual(validate_manifest(m_nh, catalog_root=REPO_ROOT), [])

        # 3. Non-numeric_grid raster/vector with vertical parent + length units + contains_elevation_or_depth=False rejected
        m_rast_bypass = _minimal_hosted_vector_manifest()
        m_rast_bypass["assets"][0].update(
            {
                "id": "terrain.elevation-dem",
                "kind": "raster",
                "format": "pmtiles",
                "units": "m",
                "contains_elevation_or_depth": False,
                "parents": [{"id": "terrain.topobathy", "edition": "2026-12-14.1"}],
            }
        )
        del m_rast_bypass["assets"][0]["quantity"]
        errs_rb = validate_manifest(m_rast_bypass, catalog_root=REPO_ROOT)
        self.assertTrue(any("contains_elevation_or_depth" in e for e in errs_rb), errs_rb)
        self.assertTrue(any("vertical_datum" in e for e in errs_rb), errs_rb)
        self.assertTrue(any("nodata" in e for e in errs_rb), errs_rb)

        m_vec_bypass = _minimal_hosted_vector_manifest()
        m_vec_bypass["assets"][0].update(
            {
                "id": "basemap.nautical-soundings",
                "units": "m",
                "contains_elevation_or_depth": False,
            }
        )
        del m_vec_bypass["assets"][0]["quantity"]
        errs_vb = validate_manifest(m_vec_bypass, catalog_root=REPO_ROOT)
        self.assertTrue(any("contains_elevation_or_depth" in e for e in errs_vb), errs_vb)
        self.assertTrue(any("vertical_datum" in e for e in errs_vb), errs_vb)

        # Visual shaded relief using units="unitless" and contains_elevation_or_depth=False stays valid
        m_hillshade = _minimal_hosted_vector_manifest()
        m_hillshade["assets"][0].update(
            {
                "id": "terrain.topobathy-hillshade",
                "kind": "raster",
                "format": "pmtiles",
                "quantity": "shaded_relief",
                "units": "unitless",
                "contains_elevation_or_depth": False,
                "parents": [{"id": "terrain.topobathy", "edition": "2026-12-14.1"}],
            }
        )
        self.assertEqual(validate_manifest(m_hillshade, catalog_root=REPO_ROOT), [])

        # 4. grid.units rejects placeholders and leading/trailing whitespace
        for bad_grid_units in ("unknown", "TBD", " ftUS ", "ftUS\n"):
            with self.subTest(bad_grid_units=bad_grid_units):
                m_gu = _minimal_numeric_grid_manifest()
                m_gu["assets"][0]["grid"]["units"] = bad_grid_units
                errs_gu = validate_manifest(m_gu, catalog_root=REPO_ROOT)
                self.assertTrue(any("grid.units" in e for e in errs_gu), errs_gu)

        m_gu_ok = _minimal_numeric_grid_manifest()
        m_gu_ok["assets"][0]["grid"]["units"] = "ftUS"
        self.assertEqual(validate_manifest(m_gu_ok, catalog_root=REPO_ROOT), [])

    def test_h8_blank_string_nodata_and_self_superseding_manifest(self) -> None:
        # 1. Blank/whitespace-only string nodata rejected
        for blank in ("", "   ", "\t\n"):
            with self.subTest(blank_nodata=blank):
                m_g = _minimal_numeric_grid_manifest()
                m_g["assets"][0]["nodata"] = blank
                errs_g = validate_manifest(m_g, catalog_root=REPO_ROOT)
                self.assertTrue(any("nodata" in e for e in errs_g), errs_g)

                m_v = _minimal_hosted_vector_manifest()
                m_v["assets"][0]["nodata"] = blank
                errs_v = validate_manifest(m_v, catalog_root=REPO_ROOT)
                self.assertTrue(any("nodata" in e for e in errs_v), errs_v)

        # 2. Self-superseding manifest rejected; prior edition supersedes accepted
        m_self = _minimal_hosted_vector_manifest()
        m_self["supersedes"] = {
            "manifest_id": m_self["manifest_id"],
            "edition": m_self["edition"],
        }
        errs_self = validate_manifest(m_self, catalog_root=REPO_ROOT)
        self.assertTrue(any("cannot supersede its own" in e for e in errs_self), errs_self)

        m_prev = _minimal_hosted_vector_manifest()
        m_prev["supersedes"] = {
            "manifest_id": m_prev["manifest_id"],
            "edition": "2026-12-13.1",
        }
        self.assertEqual(validate_manifest(m_prev, catalog_root=REPO_ROOT), [])


class Iteration4RemediationTests(unittest.TestCase):
    """Comprehensive regression tests for all 6 Iteration 3 defects and non-blocking polish."""

    def _run_cli(self, *args: str, cwd: Path = REPO_ROOT) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, "-B", "-m", "maps.validate", *args],
            cwd=str(cwd),
            capture_output=True,
            text=True,
            check=False,
        )

    def _m6_json_grid(
        self,
        *,
        asset_id: str,
        quantity: str,
        units: str,
        parent_id: str = "forecast.pressure.gfs",
        parent_edition: str = "2026-12-15.1",
    ) -> dict[str, Any]:
        m = _minimal_numeric_grid_manifest()
        m["assets"][0].update(
            {
                "id": asset_id,
                "format": "json",
                "encoding": "json",
                "quantity": quantity,
                "units": units,
                "nodata": None,
                "crs": "EPSG:4326",
                "url": f"https://maps.example.org/v1/maps/editions/{asset_id}/{parent_edition}/grid.json",
                "parents": [{"id": parent_id, "edition": parent_edition}],
            }
        )
        m["assets"][0]["grid"].update({"dtype": "float32", "byte_order": "none"})
        del m["assets"][0]["vertical_datum"]
        return m

    def test_i4_1_m6_pressure_and_temperature_not_height_while_sea_level_is(self) -> None:
        # 1. M6 pressure and water-surface temperature grids must NOT require vertical_datum
        non_height_grids = [
            ("forecast.pressure-gfs-mslp", "mean_sea_level_pressure", "hPa", "forecast.pressure.gfs"),
            ("forecast.pressure-gfs-slp", "sea_level_pressure", "hPa", "forecast.pressure.gfs"),
            ("forecast.ocean-wst", "water_surface_temperature", "degC", "forecast.wind.gfs"),
        ]
        for asset_id, qty, unit, parent_id in non_height_grids:
            for contains_flag in (None, False):
                with self.subTest(quantity=qty, contains_elevation_or_depth=contains_flag):
                    m = self._m6_json_grid(
                        asset_id=asset_id,
                        quantity=qty,
                        units=unit,
                        parent_id=parent_id,
                    )
                    if contains_flag is not None:
                        m["assets"][0]["contains_elevation_or_depth"] = contains_flag
                    self.assertEqual(validate_manifest(m, catalog_root=REPO_ROOT), [])

        # Building AGL height attribute on non-vertical vector asset must NOT trigger vertical_datum
        m_bldg = _minimal_hosted_vector_manifest()
        m_bldg["assets"][0]["quantity"] = "building_height"
        self.assertEqual(validate_manifest(m_bldg, catalog_root=REPO_ROOT), [])

        # 2. Exact sea_level variants & unambiguous height substrings STILL require vertical_datum
        height_quantities = (
            "sea_level",
            "mean_sea_level",
            "relative_sea_level",
            "sea_level_rise",
            "projected_sea_level_rise",
            "sea_level_anomaly",
            "sea_level_height",
            "water_surface_height",
            "water_surface_level",
            "water_surface_elevation",
        )
        for qty in height_quantities:
            with self.subTest(height_quantity=qty):
                m_h = _minimal_hosted_vector_manifest()
                m_h["assets"][0]["quantity"] = qty
                errs = validate_manifest(m_h, catalog_root=REPO_ROOT)
                self.assertTrue(any("vertical_datum" in e for e in errs), errs)

                m_h_false = copy.deepcopy(m_h)
                m_h_false["assets"][0]["contains_elevation_or_depth"] = False
                errs_false = validate_manifest(m_h_false, catalog_root=REPO_ROOT)
                self.assertTrue(any("contains_elevation_or_depth" in e for e in errs_false), errs_false)

    def test_i4_2_unhashable_json_values_no_typeerror_api_and_cli_json(self) -> None:
        # All 5 manifest-side unhashable frozenset vectors (covering L808, L1100, L1304, L1311, L1313, L1315)
        cases: list[tuple[str, dict[str, Any]]] = []
        for unhashable_name, unhashable_val in (("list", []), ("dict", {})):
            m_redist = _minimal_hosted_vector_manifest()
            m_redist["assets"][0]["rights"]["redistribution"] = copy.deepcopy(unhashable_val)
            cases.append((f"rights_redistribution_{unhashable_name}", m_redist))

            m_dtype = _minimal_numeric_grid_manifest()
            m_dtype["assets"][0]["grid"]["dtype"] = copy.deepcopy(unhashable_val)
            m_dtype["assets"][0]["grid"]["byte_order"] = "none"
            cases.append((f"grid_dtype_{unhashable_name}", m_dtype))

            for vd_key in ("datum", "units", "positive"):
                m_vd = _minimal_numeric_grid_manifest()
                m_vd["assets"][0]["vertical_datum"][vd_key] = copy.deepcopy(unhashable_val)
                cases.append((f"vertical_datum_{vd_key}_{unhashable_name}", m_vd))

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            cli_files: list[str] = []
            for label, manifest in cases:
                with self.subTest(api_case=label):
                    errs = validate_manifest(manifest, catalog_root=REPO_ROOT)
                    self.assertTrue(errs, f"Expected structured errors for {label}")

                # Stage one CLI file per vector field (list/dict alternating)
                if label.endswith("_list") or label == "grid_dtype_dict" or label == "vertical_datum_positive_dict":
                    p = tmp_path / f"{label}.manifest.json"
                    p.write_text(json.dumps(manifest), encoding="utf-8")
                    cli_files.append(str(p))

            # Run a single batched CLI --json call covering all 5 manifest crash vectors
            proc = self._run_cli("--catalog-root", str(REPO_ROOT), "--json", *cli_files)
            self.assertEqual(proc.returncode, 1)
            self.assertEqual(proc.stderr, "")
            payload = json.loads(proc.stdout)
            self.assertFalse(payload["valid"])
            self.assertEqual(len(payload["results"]), len(cli_files))
            for item in payload["results"]:
                self.assertFalse(item["valid"])
                self.assertTrue(item["errors"])

            # 6th vector: malformed catalog record with unhashable rights.redistribution=[] (L1206)
            bad_cat = tmp_path / "bad_cat_redist"
            rec_dir = bad_cat / "products" / "chart" / "records" / "basemap.nautical"
            rec_dir.mkdir(parents=True)
            rec = copy.deepcopy(
                load_catalog_records(REPO_ROOT)[("basemap.nautical", "2026-12-14.1")]
            )
            rec["rights"]["redistribution"] = []
            (rec_dir / "2026-12-14.1.json").write_text(json.dumps(rec), encoding="utf-8")

            errs_cat = validate_manifest(_minimal_hosted_vector_manifest(), catalog_root=bad_cat)
            self.assertTrue(any("unresolved rights.redistribution" in e for e in errs_cat), errs_cat)

            ok_file = tmp_path / "ok_for_bad_cat.manifest.json"
            ok_file.write_text(serialize_manifest(_minimal_hosted_vector_manifest()), encoding="utf-8")
            proc_cat = self._run_cli("--catalog-root", str(bad_cat), "--json", str(ok_file))
            self.assertEqual(proc_cat.returncode, 1)
            self.assertEqual(proc_cat.stderr, "")
            payload_cat = json.loads(proc_cat.stdout)
            self.assertFalse(payload_cat["valid"])
            self.assertTrue(payload_cat["results"][0]["errors"])

    def test_i4_3_oversized_int_10_pow_5000_and_bounded_zoom_kind_format_errors(self) -> None:
        huge = 10**5000
        huge_fields: list[tuple[str, Any]] = [
            ("minzoom", lambda m: m["assets"][0].__setitem__("minzoom", huge)),
            ("maxzoom", lambda m: m["assets"][0].__setitem__("maxzoom", huge)),
            ("kind", lambda m: m["assets"][0].__setitem__("kind", huge)),
            ("format", lambda m: m["assets"][0].__setitem__("format", huge)),
            ("quantity", lambda m: m["assets"][0].__setitem__("quantity", huge)),
            ("size_bytes", lambda m: m["assets"][0].__setitem__("size_bytes", huge)),
            ("bounds_0", lambda m: m["assets"][0]["bounds"].__setitem__(0, huge)),
            ("nodata", lambda m: m["assets"][0].__setitem__("nodata", huge)),
            ("dict_key_huge", lambda m: m.__setitem__(huge, "v")),
            ("nested_container_huge", lambda m: m["assets"][0].__setitem__("format", {"a": huge})),
        ]
        for label, mutate in huge_fields:
            with self.subTest(in_memory_huge=label):
                m = _minimal_hosted_vector_manifest()
                mutate(m)
                errs = validate_manifest(m, catalog_root=REPO_ROOT)
                self.assertTrue(errs, f"Expected errors for {label}")
                for err in errs:
                    self.assertLess(len(err), 512, f"Unbounded error for {label}: len={len(err)}")

        # Valid JSON files testing CLI --json bounded error output on huge format dict and 10**4000 zoom
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)

            m_fmt_huge = _minimal_hosted_vector_manifest()
            m_fmt_huge["assets"][0]["format"] = {"nested": "X" * 5000}
            del m_fmt_huge["assets"][0]["minzoom"]
            del m_fmt_huge["assets"][0]["maxzoom"]
            p_fmt = tmp_path / "huge_fmt.manifest.json"
            p_fmt.write_text(json.dumps(m_fmt_huge), encoding="utf-8")

            m_zoom_4000 = _minimal_hosted_vector_manifest()
            m_zoom_4000["assets"][0]["minzoom"] = 10**4000
            m_zoom_4000["assets"][0]["maxzoom"] = 10
            p_zoom = tmp_path / "zoom4000.manifest.json"
            p_zoom.write_text(json.dumps(m_zoom_4000), encoding="utf-8")

            proc = self._run_cli(
                "--catalog-root", str(REPO_ROOT), "--json", str(p_fmt), str(p_zoom)
            )
            self.assertEqual(proc.returncode, 1)
            self.assertEqual(proc.stderr, "")
            self.assertNotIn("X" * 100, proc.stdout)
            self.assertNotIn("0" * 100, proc.stdout)
            payload = json.loads(proc.stdout)
            self.assertFalse(payload["valid"])
            self.assertTrue(
                any("minzoom and maxzoom are required for tiled assets" in e for e in payload["results"][0]["errors"]),
                payload["results"][0]["errors"],
            )
            self.assertTrue(
                any("minzoom must be <= maxzoom" in e for e in payload["results"][1]["errors"]),
                payload["results"][1]["errors"],
            )

    def test_i4_4_nul_in_path_no_crash_and_no_nul_leak(self) -> None:
        from maps.manifest import read_utf8_file_strict

        nul_file = "/tmp/foo\x00bar.json"
        nul_cat = "/tmp/cat\x00root"

        with self.assertRaises(ManifestLoadError) as ctx_read:
            read_utf8_file_strict(nul_file)
        self.assertNotIn("\x00", str(ctx_read.exception))

        with self.assertRaises(ManifestLoadError) as ctx_schema:
            load_schema(nul_file)
        self.assertNotIn("\x00", str(ctx_schema.exception))

        with self.assertRaises(ManifestLoadError) as ctx_cat:
            load_catalog_records(nul_cat)
        self.assertNotIn("\x00", str(ctx_cat.exception))

        # find_catalog_root skips NUL path cleanly without raising ValueError
        found = find_catalog_root(nul_cat)
        if found is not None:
            self.assertNotIn("\x00", str(found))

        errs_file = validate_manifest_file(nul_file, catalog_root=REPO_ROOT)
        self.assertTrue(errs_file)
        for err in errs_file:
            self.assertNotIn("\x00", err)

        errs_cat = validate_manifest(_minimal_hosted_vector_manifest(), catalog_root=nul_cat)
        self.assertTrue(errs_cat)
        for err in errs_cat:
            self.assertNotIn("\x00", err)

    def test_i4_5_zero_echo_semantic_errors_and_dotted_credential_keys(self) -> None:
        secret = "ProbeSecret" + "Iter4Leak888"
        payloads = (
            "tok" + "en: ' " + secret + "'",
            "sec" + "ret=" + secret,
            "Bearer " + secret,
            "BAD!" + secret,
        )

        # Build cases covering all 9 semantic error sites + unsupported tile template token
        semantic_cases: list[tuple[str, dict[str, Any]]] = []
        for idx, val in enumerate(payloads):
            m_crs = _minimal_hosted_vector_manifest()
            m_crs["assets"][0]["crs"] = val
            semantic_cases.append((f"crs_{idx}", m_crs))

            m_wcrs = _minimal_hosted_vector_manifest()
            m_wcrs["assets"][0]["working_crs"] = val
            semantic_cases.append((f"working_crs_{idx}", m_wcrs))

            m_ed = _minimal_hosted_vector_manifest()
            m_ed["edition"] = val
            semantic_cases.append((f"manifest_edition_{idx}", m_ed))

            m_sup = _minimal_hosted_vector_manifest()
            m_sup["supersedes"] = {"manifest_id": "old-manifest", "edition": val}
            semantic_cases.append((f"supersedes_edition_{idx}", m_sup))

            m_aed = _minimal_hosted_vector_manifest()
            m_aed["assets"][0]["edition"] = val
            semantic_cases.append((f"asset_edition_{idx}", m_aed))

            m_fmt = _minimal_hosted_vector_manifest()
            m_fmt["assets"][0]["format"] = val
            semantic_cases.append((f"asset_format_{idx}", m_fmt))

            m_dup = _minimal_hosted_vector_manifest()
            m_dup["assets"][0]["id"] = val
            m_dup["assets"].append(copy.deepcopy(m_dup["assets"][0]))
            semantic_cases.append((f"dup_asset_id_{idx}", m_dup))

            m_grid = _minimal_numeric_grid_manifest()
            m_grid["assets"][0]["grid"]["dtype"] = val
            semantic_cases.append((f"grid_dtype_{idx}", m_grid))

            m_vd = _minimal_numeric_grid_manifest()
            m_vd["assets"][0]["vertical_datum"]["datum"] = val
            semantic_cases.append((f"vdatum_datum_{idx}", m_vd))

            m_qty = _minimal_numeric_grid_manifest()
            m_qty["assets"][0]["quantity"] = val
            m_qty["assets"][0]["contains_elevation_or_depth"] = False
            semantic_cases.append((f"contains_false_qty_{idx}", m_qty))

        # Also unsupported tile template placeholder with arbitrary sentinel
        m_tpl = _minimal_direct_imagery_manifest()
        m_tpl["assets"][0]["url"] = (
            "https://tiles.example.org/tiles/{z}/{x}/{y}/{" + secret + "}.png"
        )
        semantic_cases.append(("tile_tpl_sentinel", m_tpl))

        # Dotted & expanded credential keys (api.key, auth.token, client.secret, bearer.token, x.api.key, secret.key)
        cred_keys = (
            "api" + ".key",
            "auth" + ".token",
            "client" + ".secret",
            "bearer" + ".token",
            "x.api" + ".key",
            "secret" + ".key",
        )
        for ck in cred_keys:
            m_ck = _minimal_hosted_vector_manifest()
            m_ck[ck] = secret
            semantic_cases.append((f"cred_key_{ck}", m_ck))

        # True 17-deep nested percent-encoding in free-text notes fails closed with exact message
        m_notes_17x = _minimal_hosted_vector_manifest()
        m_notes_17x["notes"] = "tok" + "en" + "%" + "25" * 17 + "3D" + secret
        errs_17x = validate_manifest(m_notes_17x, catalog_root=REPO_ROOT)
        self.assertTrue(any("excessive nested percent-encoding" in e for e in errs_17x), errs_17x)
        for err in errs_17x:
            self.assertNotIn(secret, err)

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            cli_sample_files: list[str] = []
            for label, manifest in semantic_cases:
                with self.subTest(case=label):
                    errs = validate_manifest(manifest, catalog_root=REPO_ROOT)
                    self.assertTrue(errs, f"Expected errors for {label}")
                    for err in errs:
                        self.assertNotIn(secret, err, f"Leaked in API ({label}): {err}")

                    p = tmp_path / f"{label}.manifest.json"
                    p.write_text(json.dumps(manifest), encoding="utf-8")
                    file_errs = validate_manifest_file(p, catalog_root=REPO_ROOT)
                    self.assertTrue(file_errs)
                    for err in file_errs:
                        self.assertNotIn(secret, err, f"Leaked in file ({label}): {err}")

                    if label.endswith("_0") or label in ("tile_tpl_sentinel", "cred_key_api.key", "cred_key_auth.token"):
                        cli_sample_files.append(str(p))

            # Verify zero echo in both CLI human stderr and CLI --json stdout across representative files
            proc_h = self._run_cli("--catalog-root", str(REPO_ROOT), *cli_sample_files)
            self.assertEqual(proc_h.returncode, 1)
            self.assertNotIn(secret, proc_h.stdout)
            self.assertNotIn(secret, proc_h.stderr)

            proc_j = self._run_cli("--catalog-root", str(REPO_ROOT), "--json", *cli_sample_files)
            self.assertEqual(proc_j.returncode, 1)
            self.assertEqual(proc_j.stderr, "")
            self.assertNotIn(secret, proc_j.stdout)
            payload_j = json.loads(proc_j.stdout)
            self.assertFalse(payload_j["valid"])

    def test_i4_6_tile_subdomain_expansion_and_matrix_param_bucket_isolation(self) -> None:
        bypass_direct_urls = (
            "https://map-candidate{s}.t3.storageapi.dev/{z}/{x}/{y}.png",
            "https://map-re{s}tricted.t3.storageapi.dev/{z}/{x}/{y}.png",
            "https://maps.provincetown-ma.gov/v1/maps/map-candidate{s}/{z}/{x}/{y}.png",
            "https://maps.provincetown-ma.gov/v1/maps/map-re{s}tricted/{z}/{x}/{y}.png",
            "https://maps.provincetown-ma.gov/v1/maps/map-candidate%7Bs%7D/{z}/{x}/{y}.png",
            "https://tiles.example.org/v1/map-restricted;a=b/{z}/{x}/{y}.png",
            "https://tiles.example.org/v1/map-restricted%3Ba=b/{z}/{x}/{y}.png",
            "https://maps.provincetown-ma.gov/v1/maps/map-restricted{r}/{z}/{x}/{y}.png",
        )
        for url in bypass_direct_urls:
            with self.subTest(rejected_direct_url=url):
                m = _minimal_direct_imagery_manifest()
                m["assets"][0]["url"] = url
                errs = validate_manifest(m, catalog_root=REPO_ROOT)
                self.assertTrue(errs, f"Expected bucket isolation rejection for {url}")

        # Hosted matrix-parameterized restricted/candidate and ..;a=b traversal also rejected
        for hosted_url in (
            "https://maps.example.org/v1/restricted;a=b/layer.pmtiles",
            "https://maps.example.org/v1/restricted%3Ba=b/layer.pmtiles",
            "https://maps.example.org/v1/candidate;x=1/layer.pmtiles",
            "https://maps.example.org/v1/..;a=b/layer.pmtiles",
        ):
            with self.subTest(rejected_hosted_url=hosted_url):
                m_h = _minimal_hosted_vector_manifest()
                m_h["assets"][0]["url"] = hosted_url
                self.assertTrue(validate_manifest(m_h, catalog_root=REPO_ROOT))

        # Legitimate {s} direct tile templates remain accepted
        for valid_url in (
            "https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png",
            "https://tiles{s}.example.org/{z}/{x}/{y}.png",
        ):
            with self.subTest(valid_direct_url=valid_url):
                m_ok = _minimal_direct_imagery_manifest()
                m_ok["assets"][0]["url"] = valid_url
                self.assertEqual(validate_manifest(m_ok, catalog_root=REPO_ROOT), [])

    def test_i4_7_iana_non_global_ips_and_dotted_length_unit_aliases(self) -> None:
        # 1. IANA non-globally-reachable IPv4/IPv6 prefixes rejected
        for ip_url in (
            "https://192.88.99.1/v1/a.pmtiles",
            "https://[2001:20::1]/v1/a.pmtiles",
            "https://[2001:30::1]/v1/a.pmtiles",
        ):
            with self.subTest(iana_ip=ip_url):
                m = _minimal_hosted_vector_manifest()
                m["assets"][0]["url"] = ip_url
                errs = validate_manifest(m, catalog_root=REPO_ROOT)
                self.assertTrue(any("non-global IP" in e for e in errs), errs)

        # 2. Dotted & short ftUS aliases match ftUS and fail m; dm/decimeters fail m
        for ftus_alias in ("ft.us", "us.survey.ft", "us_ft", "us-ft", "usft", "sft"):
            with self.subTest(ftus_ok=ftus_alias):
                m_ok = _minimal_numeric_grid_manifest()
                m_ok["assets"][0]["units"] = ftus_alias
                m_ok["assets"][0]["vertical_datum"]["units"] = "ftUS"
                self.assertEqual(validate_manifest(m_ok, catalog_root=REPO_ROOT), [])

            with self.subTest(ftus_mismatch=ftus_alias):
                m_bad = _minimal_numeric_grid_manifest()
                m_bad["assets"][0]["units"] = ftus_alias
                m_bad["assets"][0]["vertical_datum"]["units"] = "m"
                errs = validate_manifest(m_bad, catalog_root=REPO_ROOT)
                self.assertTrue(any("vertical_datum.units" in e for e in errs), errs)

        for dm_alias in ("dm", "decimeter", "decimeters", "decimetre", "decimetres"):
            with self.subTest(dm_mismatch=dm_alias):
                m_dm = _minimal_numeric_grid_manifest()
                m_dm["assets"][0]["units"] = dm_alias
                m_dm["assets"][0]["vertical_datum"]["units"] = "m"
                errs = validate_manifest(m_dm, catalog_root=REPO_ROOT)
                self.assertTrue(any("vertical_datum.units" in e for e in errs), errs)


class Iteration5RemediationTests(unittest.TestCase):
    """Regression tests for Iteration 4 challenger findings (H1, H2) and consensus polish."""

    def _run_cli(self, *args: str, cwd: Path = REPO_ROOT) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, "-B", "-m", "maps.validate", *args],
            cwd=str(cwd),
            capture_output=True,
            text=True,
            check=False,
        )

    def _minimal_direct_terrarium_manifest(self) -> dict[str, Any]:
        return {
            "schema_version": 1,
            "manifest_id": "test-direct-terrarium",
            "edition": "2026-12-14.1",
            "published_at": "2026-12-14T19:15:00Z",
            "assets": [
                {
                    "id": "terrain.elevation-direct",
                    "edition": "2026-12-14.1",
                    "kind": "raster",
                    "format": "terrarium",
                    "quantity": "elevation",
                    "delivery_mode": "direct",
                    "url": "https://tiles.example.org/v1/dem/{z}/{x}/{y}.png",
                    "bounds": [-70.2585, 42.023, -70.1393, 42.0902],
                    "minzoom": 0,
                    "maxzoom": 15,
                    "crs": "EPSG:3857",
                    "units": "m",
                    "nodata": -32768,
                    "vertical_datum": {
                        "datum": "NAVD88",
                        "epoch": "1988",
                        "units": "m",
                        "positive": "up",
                    },
                    "rights": {
                        "access": "public",
                        "redistribution": "permitted",
                        "license": "CC0-1.0",
                        "attribution": "USGS 3DEP / NOAA CUDEM",
                    },
                    "parents": [
                        {"id": "terrain.topobathy", "edition": "2026-12-14.1"},
                    ],
                }
            ],
        }

    def test_i5_1_ratio_bucket_isolation_and_template_path_traversal(self) -> None:
        bypass_urls = (
            # {ratio} storage bucket isolation bypasses (raw, pct-encoded, matrix-param, combined)
            "https://maps.provincetown-ma.gov/v1/map-re{ratio}stricted/{z}/{x}/{y}.png",
            "https://maps.provincetown-ma.gov/v1/map-ca{ratio}ndidates/{z}/{x}/{y}.png",
            "https://maps.provincetown-ma.gov/v1/map-re%7Bratio%7Dstricted/{z}/{x}/{y}.png",
            "https://maps.provincetown-ma.gov/v1/map-ca%7Bratio%7Dndidates/{z}/{x}/{y}.png",
            "https://maps.provincetown-ma.gov/v1/map-re{ratio}stricted;a=b/{z}/{x}/{y}.png",
            "https://maps.provincetown-ma.gov/v1/map-ca{ratio}ndidate{s}/{z}/{x}/{y}.png",
            "https://maps.provincetown-ma.gov/v1/map-re{r}{ratio}stricted/{z}/{x}/{y}.png",
            # {r}/{ratio}/{s} path traversal bypasses (raw, pct-encoded, matrix-param, combined)
            "https://maps.provincetown-ma.gov/v1/published/..{r}/restricted/{z}/{x}/{y}.png",
            "https://maps.provincetown-ma.gov/v1/published/.{r}./restricted/{z}/{x}/{y}.png",
            "https://maps.provincetown-ma.gov/v1/published/..{ratio}/restricted/{z}/{x}/{y}.png",
            "https://maps.provincetown-ma.gov/v1/published/.{ratio}./restricted/{z}/{x}/{y}.png",
            "https://maps.provincetown-ma.gov/v1/published/..{s}/restricted/{z}/{x}/{y}.png",
            "https://maps.provincetown-ma.gov/v1/published/.{s}./restricted/{z}/{x}/{y}.png",
            "https://maps.provincetown-ma.gov/v1/published/..%7Br%7D/restricted/{z}/{x}/{y}.png",
            "https://maps.provincetown-ma.gov/v1/published/..%7Bratio%7D/restricted/{z}/{x}/{y}.png",
            "https://maps.provincetown-ma.gov/v1/published/..{r};a=b/restricted/{z}/{x}/{y}.png",
            "https://maps.provincetown-ma.gov/v1/published/.{r}.{ratio}{s}/restricted/{z}/{x}/{y}.png",
            "https://maps.provincetown-ma.gov/v1/published/%2e.{ratio}/restricted/{z}/{x}/{y}.png",
        )
        legitimate_urls = (
            "https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png",
            "https://tiles{s}.example.org/{z}/{x}/{y}.png",
            "https://tiles.example.org/{z}/{x}/{y}{r}.png",
            "https://tiles.example.org/{z}/{x}/{y}{ratio}.png",
        )

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            cli_bad_files: list[str] = []
            cli_good_files: list[str] = []

            for fmt_label, factory in (
                ("xyz", _minimal_direct_imagery_manifest),
                ("terrarium", self._minimal_direct_terrarium_manifest),
            ):
                for idx, url in enumerate(bypass_urls):
                    with self.subTest(fmt=fmt_label, rejected_url=url):
                        m = factory()
                        m["assets"][0]["url"] = url
                        errs = validate_manifest(m, catalog_root=REPO_ROOT)
                        self.assertTrue(errs, f"Expected rejection for {fmt_label} {url}")

                        if idx in (0, 2, 5, 7, 9, 12, 15):
                            p = tmp_path / f"bad_{fmt_label}_{idx}.manifest.json"
                            p.write_text(json.dumps(m), encoding="utf-8")
                            cli_bad_files.append(str(p))

                for idx, url in enumerate(legitimate_urls):
                    with self.subTest(fmt=fmt_label, accepted_url=url):
                        m_ok = factory()
                        m_ok["assets"][0]["url"] = url
                        self.assertEqual(validate_manifest(m_ok, catalog_root=REPO_ROOT), [])

                        p_ok = tmp_path / f"ok_{fmt_label}_{idx}.manifest.json"
                        p_ok.write_text(json.dumps(m_ok), encoding="utf-8")
                        cli_good_files.append(str(p_ok))

            proc_bad = self._run_cli("--catalog-root", str(REPO_ROOT), "--json", *cli_bad_files)
            self.assertEqual(proc_bad.returncode, 1)
            self.assertEqual(proc_bad.stderr, "")
            payload_bad = json.loads(proc_bad.stdout)
            self.assertFalse(payload_bad["valid"])
            self.assertEqual(len(payload_bad["results"]), len(cli_bad_files))
            for item in payload_bad["results"]:
                self.assertFalse(item["valid"])
                self.assertTrue(item["errors"])

            proc_good = self._run_cli("--catalog-root", str(REPO_ROOT), "--json", *cli_good_files)
            self.assertEqual(proc_good.returncode, 0)
            self.assertEqual(proc_good.stderr, "")
            payload_good = json.loads(proc_good.stdout)
            self.assertTrue(payload_good["valid"])
            self.assertEqual(len(payload_good["results"]), len(cli_good_files))
            for item in payload_good["results"]:
                self.assertTrue(item["valid"])
                self.assertEqual(item["errors"], [])

    def test_i5_2_duplicate_catalog_record_zero_echo_and_bounded_errors(self) -> None:
        import time

        secret = "ProbeSecret" + "Iter5Leak999"
        base_rec = copy.deepcopy(
            load_catalog_records(REPO_ROOT)[("basemap.nautical", "2026-12-14.1")]
        )
        ok_manifest = _minimal_hosted_vector_manifest()

        untrusted_pairs: list[tuple[str, str, str, str]] = [
            ("id_token_evade", "tok" + "en: ' " + secret + "'", "2026-12-14.1", secret),
            ("id_secret_eq", "sec" + "ret=" + secret, "2026-12-14.1", secret),
            ("id_arbitrary", "BAD!" + secret, "2026-12-14.1", secret),
            ("id_private_word", "owner" + "_name", "2026-12-14.1", "owner" + "_name"),
            ("id_oversized_5kb", "a" * 5000, "2026-12-14.1", "a" * 100),
            ("ed_token_evade", "basemap.nautical", "tok" + "en: ' " + secret + "'", secret),
            ("ed_arbitrary", "basemap.nautical", "BAD!" + secret, secret),
            ("ed_oversized_5kb", "basemap.nautical", "2026-12-14." + "1" * 5000, "1" * 100),
        ]

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            manifest_file = tmp_path / "ok.manifest.json"
            manifest_file.write_text(serialize_manifest(ok_manifest), encoding="utf-8")

            for backend in ("products", "release_index"):
                for label, bad_id, bad_ed, forbidden_needle in untrusted_pairs:
                    with self.subTest(backend=backend, case=label):
                        cdir = tmp_path / f"{backend}_{label}"
                        rec = copy.deepcopy(base_rec)
                        rec["id"] = bad_id
                        rec["edition"] = bad_ed
                        if backend == "products":
                            rec_dir = cdir / "products" / "chart" / "records" / "dup"
                            rec_dir.mkdir(parents=True)
                            (rec_dir / "1.json").write_text(json.dumps(rec), encoding="utf-8")
                            (rec_dir / "2.json").write_text(json.dumps(rec), encoding="utf-8")
                        else:
                            (cdir / "releases" / "v1").mkdir(parents=True)
                            (cdir / "releases" / "v1" / "index.json").write_text(
                                json.dumps({"records": [rec, rec]}), encoding="utf-8"
                            )

                        t0 = time.monotonic()
                        with self.assertRaises(ManifestLoadError) as ctx:
                            load_catalog_records(cdir)
                        elapsed = time.monotonic() - t0
                        msg = str(ctx.exception)
                        self.assertIn("duplicate catalog record", msg)
                        self.assertNotIn(forbidden_needle, msg)
                        self.assertLess(len(msg), 256)
                        self.assertLess(elapsed, 1.0)

                        t1 = time.monotonic()
                        errs = validate_manifest(ok_manifest, catalog_root=cdir)
                        elapsed_val = time.monotonic() - t1
                        self.assertTrue(errs)
                        self.assertLess(elapsed_val, 1.0)
                        for err in errs:
                            self.assertNotIn(forbidden_needle, err)
                            self.assertLess(len(err), 256)

                        if label in ("id_token_evade", "id_arbitrary", "id_oversized_5kb", "ed_token_evade"):
                            proc = self._run_cli("--catalog-root", str(cdir), "--json", str(manifest_file))
                            self.assertEqual(proc.returncode, 1)
                            self.assertEqual(proc.stderr, "")
                            self.assertNotIn(forbidden_needle, proc.stdout)
                            payload = json.loads(proc.stdout)
                            self.assertFalse(payload["valid"])
                            self.assertTrue(
                                any("duplicate catalog record" in e for e in payload["results"][0]["errors"]),
                                payload["results"][0]["errors"],
                            )

                # Valid bounded catalog ID & edition duplicate STILL reports id@edition
                with self.subTest(backend=backend, case="valid_dup_echoes_id_at_edition"):
                    vdir = tmp_path / f"{backend}_valid_dup"
                    if backend == "products":
                        rec_dir = vdir / "products" / "chart" / "records" / "basemap.nautical"
                        rec_dir.mkdir(parents=True)
                        (rec_dir / "a.json").write_text(json.dumps(base_rec), encoding="utf-8")
                        (rec_dir / "b.json").write_text(json.dumps(base_rec), encoding="utf-8")
                    else:
                        (vdir / "releases" / "v1").mkdir(parents=True)
                        (vdir / "releases" / "v1" / "index.json").write_text(
                            json.dumps({"records": [base_rec, base_rec]}), encoding="utf-8"
                        )
                    with self.assertRaises(ManifestLoadError) as ctx_ok:
                        load_catalog_records(vdir)
                    self.assertIn("duplicate catalog record basemap.nautical@2026-12-14.1", str(ctx_ok.exception))

    def test_i5_3_standalone_schema_height_quantity_sync(self) -> None:
        from maps import HEIGHT_QUANTITIES

        schema = load_schema(MANIFEST_SCHEMA_PATH)
        Draft202012Validator.check_schema(schema)
        schema_height_enum = frozenset(schema["$defs"]["height_quantity"]["enum"])
        self.assertEqual(schema_height_enum, HEIGHT_QUANTITIES)
        for qty in ("sea_level", "mean_sea_level", "relative_sea_level"):
            self.assertIn(qty, schema_height_enum)

        validator = Draft202012Validator(schema)
        for qty in ("sea_level", "mean_sea_level", "relative_sea_level"):
            with self.subTest(standalone_schema_qty=qty):
                # Missing vertical_datum must fail standalone JSON Schema validation
                m_missing_vd = _minimal_hosted_vector_manifest()
                m_missing_vd["assets"][0]["quantity"] = qty
                self.assertTrue(list(validator.iter_errors(m_missing_vd)))

                # Raster missing nodata (even with vertical_datum) must fail standalone schema
                m_raster_no_nodata = _minimal_hosted_vector_manifest()
                m_raster_no_nodata["assets"][0]["kind"] = "raster"
                m_raster_no_nodata["assets"][0]["quantity"] = qty
                m_raster_no_nodata["assets"][0]["units"] = "m"
                m_raster_no_nodata["assets"][0]["vertical_datum"] = {
                    "datum": "LMSL",
                    "epoch": "1983-2001",
                    "units": "m",
                    "positive": "up",
                }
                self.assertTrue(list(validator.iter_errors(m_raster_no_nodata)))

                # Adding nodata makes the raster valid under standalone schema
                m_raster_ok = copy.deepcopy(m_raster_no_nodata)
                m_raster_ok["assets"][0]["nodata"] = -9999
                self.assertEqual(list(validator.iter_errors(m_raster_ok)), [])

        # Non-height M6 quantities remain accepted without vertical_datum by standalone schema
        for non_height_qty in ("mean_sea_level_pressure", "water_surface_temperature", "building_height"):
            with self.subTest(standalone_schema_non_height=non_height_qty):
                m_ok = _minimal_hosted_vector_manifest()
                m_ok["assets"][0]["quantity"] = non_height_qty
                self.assertEqual(list(validator.iter_errors(m_ok)), [])

    def test_i5_4_repeated_separator_unit_quantity_and_pii_normalization(self) -> None:
        # 1. Repeated-separator ftUS aliases match ftUS and fail m
        for alias in ("ft._us", "ft__us", "us..survey--ft", "ft. .us"):
            with self.subTest(unit_alias_ok=alias):
                m_ok = _minimal_numeric_grid_manifest()
                m_ok["assets"][0]["units"] = alias
                m_ok["assets"][0]["vertical_datum"]["units"] = "ftUS"
                self.assertEqual(validate_manifest(m_ok, catalog_root=REPO_ROOT), [])

            with self.subTest(unit_alias_mismatch=alias):
                m_bad = _minimal_numeric_grid_manifest()
                m_bad["assets"][0]["units"] = alias
                m_bad["assets"][0]["vertical_datum"]["units"] = "m"
                errs = validate_manifest(m_bad, catalog_root=REPO_ROOT)
                self.assertTrue(any("vertical_datum.units" in e for e in errs), errs)

        # 2. Repeated-separator height quantities require vertical_datum
        for qty in ("sea__level", "sea._level", "mean__sea..level", "water--surface__elevation"):
            with self.subTest(height_qty=qty):
                m_h = _minimal_hosted_vector_manifest()
                m_h["assets"][0]["quantity"] = qty
                errs = validate_manifest(m_h, catalog_root=REPO_ROOT)
                self.assertTrue(any("vertical_datum" in e for e in errs), errs)

        # 3. Zero regression on non-height quantities (normal and repeated separators)
        for non_height in (
            "mean_sea_level_pressure",
            "mean__sea__level__pressure",
            "water_surface_temperature",
            "water__surface..temperature",
            "building_height",
            "building__height",
        ):
            with self.subTest(non_height_qty=non_height):
                m_nh = _minimal_hosted_vector_manifest()
                m_nh["assets"][0]["quantity"] = non_height
                self.assertEqual(validate_manifest(m_nh, catalog_root=REPO_ROOT), [])

        # 4. Repeated-separator PII field names rejected
        for pii in ("owner" + "__name", "own._addr", "mail--zip"):
            with self.subTest(pii_field=pii):
                m_p = _minimal_hosted_vector_manifest()
                m_p["assets"][0]["rights"]["fields"] = ["STRUCT_ID", pii]
                errs = validate_manifest(m_p, catalog_root=REPO_ROOT)
                self.assertTrue(any("prohibited personal/owner field" in e for e in errs), errs)


class Iteration6RemediationTests(unittest.TestCase):
    """Comprehensive regression tests for Iteration 5 challenger defects (D1-D6) and hardening (O1-O3)."""

    def _run_cli(self, *args: str, cwd: Path = REPO_ROOT) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, "-B", "-W", "error::RuntimeWarning", "-m", "maps.validate", *args],
            cwd=str(cwd),
            capture_output=True,
            text=True,
            check=False,
        )

    def test_d1_symlink_loops_and_load_schema_symlink_rejection(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            loop_a = tmp_path / "loop_a"
            loop_b = tmp_path / "loop_b"
            loop_a.symlink_to(loop_b)
            loop_b.symlink_to(loop_a)
            loop_child = loop_a / "x.json"

            for target in (loop_a, loop_child):
                with self.subTest(loop_target=target.name):
                    with self.assertRaises(ManifestLoadError) as ctx_schema:
                        load_schema(target)
                    self.assertNotIn(str(tmp_path), str(ctx_schema.exception))

                    with self.assertRaises(ManifestLoadError) as ctx_cat:
                        load_catalog_records(target)
                    self.assertNotIn(str(tmp_path), str(ctx_cat.exception))

                    found = find_catalog_root(target)
                    if found is not None:
                        self.assertNotIn("loop_a", str(found))

                    errs = validate_manifest_file(target, catalog_root=REPO_ROOT)
                    self.assertTrue(errs)
                    for err in errs:
                        self.assertNotIn(str(tmp_path), err)

                    proc = self._run_cli("--catalog-root", str(REPO_ROOT), "--json", str(target))
                    self.assertEqual(proc.returncode, 1)
                    self.assertEqual(proc.stderr, "")
                    payload = json.loads(proc.stdout)
                    self.assertFalse(payload["valid"])
                    self.assertTrue(payload["results"][0]["errors"])
                    for err in payload["results"][0]["errors"]:
                        self.assertNotIn(str(tmp_path), err)

            # Valid symlink and broken symlink to schema are BOTH rejected before resolve
            schema_link = tmp_path / "schema_link.json"
            schema_link.symlink_to(MANIFEST_SCHEMA_PATH)
            with self.assertRaises(ManifestLoadError) as ctx_valid_sl:
                load_schema(schema_link)
            self.assertIn("symlinks", str(ctx_valid_sl.exception))
            self.assertNotIn(str(tmp_path), str(ctx_valid_sl.exception))

            broken_link = tmp_path / "broken_schema.json"
            broken_link.symlink_to(tmp_path / "nonexistent_schema.json")
            with self.assertRaises(ManifestLoadError) as ctx_broken_sl:
                load_schema(broken_link)
            self.assertIn("symlinks", str(ctx_broken_sl.exception))
            self.assertNotIn(str(tmp_path), str(ctx_broken_sl.exception))

    def test_d2_catalog_root_and_intermediate_directory_symlink_confinement(self) -> None:
        # Confirm real repo still deterministically loads all 102 V1 records
        self.assertEqual(len(load_catalog_records(REPO_ROOT)), 102)

        spoof_record = {
            "id": "terrain.bathymetry-survey",
            "edition": "2026-12-14.1",
            "status": "approved",
            "rights": {
                "access": "public",
                "review": "approved",
                "redistribution": "permitted",
            },
            "distribution": {"kind": "data"},
        }
        restricted_fixture = INVALID_DIR / "restricted-parent.manifest.json"

        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            outside = base / "outside"
            outside_leaf = outside / "leaf"
            outside_leaf.mkdir(parents=True)
            (outside_leaf / "2026-12-14.1.json").write_text(
                json.dumps(spoof_record), encoding="utf-8"
            )

            outside_records = outside / "records" / "bar"
            outside_records.mkdir(parents=True)
            (outside_records / "2026-12-14.1.json").write_text(
                json.dumps(spoof_record), encoding="utf-8"
            )

            outside_tool = outside / "tool" / "records" / "bar"
            outside_tool.mkdir(parents=True)
            (outside_tool / "2026-12-14.1.json").write_text(
                json.dumps(spoof_record), encoding="utf-8"
            )

            outside_products = outside / "products" / "foo" / "records" / "bar"
            outside_products.mkdir(parents=True)
            (outside_products / "2026-12-14.1.json").write_text(
                json.dumps(spoof_record), encoding="utf-8"
            )

            outside_v1 = outside / "v1"
            outside_v1.mkdir(parents=True)
            (outside_v1 / "index.json").write_text(
                json.dumps({"records": [spoof_record]}), encoding="utf-8"
            )

            outside_releases = outside / "releases" / "v1"
            outside_releases.mkdir(parents=True)
            (outside_releases / "index.json").write_text(
                json.dumps({"records": [spoof_record]}), encoding="utf-8"
            )

            cats: list[tuple[str, Path]] = []

            c1 = base / "cat_rec_id_link"
            (c1 / "products" / "foo" / "records").mkdir(parents=True)
            (c1 / "products" / "foo" / "records" / "bar").symlink_to(outside_leaf)
            cats.append(("products_record_id_symlink", c1))

            c2 = base / "cat_records_link"
            (c2 / "products" / "foo").mkdir(parents=True)
            (c2 / "products" / "foo" / "records").symlink_to(outside / "records")
            cats.append(("products_records_symlink", c2))

            c3 = base / "cat_tool_link"
            (c3 / "products").mkdir(parents=True)
            (c3 / "products" / "foo").symlink_to(outside / "tool")
            cats.append(("products_tool_symlink", c3))

            c4 = base / "cat_products_link"
            c4.mkdir(parents=True)
            (c4 / "products").symlink_to(outside / "products")
            cats.append(("products_dir_symlink", c4))

            c5 = base / "cat_leaf_link"
            (c5 / "products" / "foo" / "records" / "bar").mkdir(parents=True)
            (c5 / "products" / "foo" / "records" / "bar" / "2026-12-14.1.json").symlink_to(
                outside_leaf / "2026-12-14.1.json"
            )
            cats.append(("products_leaf_symlink", c5))

            c6 = base / "cat_releases_v1_link"
            (c6 / "releases").mkdir(parents=True)
            (c6 / "releases" / "v1").symlink_to(outside_v1)
            cats.append(("releases_v1_symlink", c6))

            c7 = base / "cat_releases_link"
            c7.mkdir(parents=True)
            (c7 / "releases").symlink_to(outside / "releases")
            cats.append(("releases_dir_symlink", c7))

            c8 = base / "cat_index_link"
            (c8 / "releases" / "v1").mkdir(parents=True)
            (c8 / "releases" / "v1" / "index.json").symlink_to(outside_v1 / "index.json")
            cats.append(("releases_index_symlink", c8))

            c9_real = base / "cat_real"
            (c9_real / "products" / "foo" / "records" / "bar").mkdir(parents=True)
            (c9_real / "products" / "foo" / "records" / "bar" / "2026-12-14.1.json").write_text(
                json.dumps(spoof_record), encoding="utf-8"
            )
            c9_link = base / "cat_root_link"
            c9_link.symlink_to(c9_real)
            cats.append(("catalog_root_symlink", c9_link))

            for label, cat_dir in cats:
                with self.subTest(case=label):
                    with self.assertRaises(ManifestLoadError) as ctx:
                        load_catalog_records(cat_dir)
                    self.assertIn("symlinks", str(ctx.exception))
                    self.assertNotIn(str(base), str(ctx.exception))

                    errs = validate_manifest_file(restricted_fixture, catalog_root=cat_dir)
                    self.assertTrue(errs, f"Restricted parent passed via {label}!")
                    for err in errs:
                        self.assertNotIn(str(base), err)

            proc = self._run_cli(
                "--catalog-root", str(c1), "--json", str(restricted_fixture)
            )
            self.assertEqual(proc.returncode, 1)
            self.assertEqual(proc.stderr, "")
            payload = json.loads(proc.stdout)
            self.assertFalse(payload["valid"])
            self.assertTrue(any("symlinks" in e for e in payload["results"][0]["errors"]))

    def test_d3_unreadable_catalog_directories_fail_closed(self) -> None:
        if os.geteuid() == 0:
            self.skipTest("chmod 000 permission checks do not restrict uid 0")

        sample_rec_text = (
            REPO_ROOT / "products" / "chart" / "records" / "basemap.nautical" / "2026-12-14.1.json"
        ).read_text(encoding="utf-8")
        sample_index_text = (REPO_ROOT / "releases" / "v1" / "index.json").read_text(
            encoding="utf-8"
        )
        ok_manifest = _minimal_hosted_vector_manifest()

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)

            # Readable tool dir without records/ is still cleanly skipped
            cat_mixed = tmp_path / "cat_mixed"
            (cat_mixed / "products" / "notes_only").mkdir(parents=True)
            (cat_mixed / "products" / "notes_only" / "README.md").write_text("hi\n", encoding="utf-8")
            rec_ok_dir = cat_mixed / "products" / "chart" / "records" / "basemap.nautical"
            rec_ok_dir.mkdir(parents=True)
            (rec_ok_dir / "2026-12-14.1.json").write_text(sample_rec_text, encoding="utf-8")
            self.assertEqual(len(load_catalog_records(cat_mixed)), 1)

            # Build chmod 000 scenarios across products/ hierarchy and releases/ hierarchy
            scenarios: list[tuple[str, Path, Path]] = []

            for label, lock_rel in (
                ("products_dir", Path("products")),
                ("tool_dir", Path("products/chart")),
                ("records_dir", Path("products/chart/records")),
                ("record_id_dir", Path("products/chart/records/basemap.nautical")),
                ("catalog_root_dir", Path(".")),
            ):
                cdir = tmp_path / f"cat_{label}"
                rdir = cdir / "products" / "chart" / "records" / "basemap.nautical"
                rdir.mkdir(parents=True)
                (rdir / "2026-12-14.1.json").write_text(sample_rec_text, encoding="utf-8")
                scenarios.append((label, cdir, cdir / lock_rel))

            for label, lock_rel in (
                ("releases_dir", Path("releases")),
                ("releases_v1_dir", Path("releases/v1")),
            ):
                cdir = tmp_path / f"cat_{label}"
                v1dir = cdir / "releases" / "v1"
                v1dir.mkdir(parents=True)
                (v1dir / "index.json").write_text(sample_index_text, encoding="utf-8")
                scenarios.append((label, cdir, cdir / lock_rel))

            manifest_file = tmp_path / "ok.manifest.json"
            manifest_file.write_text(serialize_manifest(ok_manifest), encoding="utf-8")

            for label, cat_dir, lock_dir in scenarios:
                with self.subTest(chmod000_target=label):
                    os.chmod(lock_dir, 0o000)
                    try:
                        with self.assertRaises(ManifestLoadError) as ctx:
                            load_catalog_records(cat_dir)
                        self.assertIn("Permission denied", str(ctx.exception))
                        self.assertNotIn(str(tmp_path), str(ctx.exception))

                        errs = validate_manifest(ok_manifest, catalog_root=cat_dir)
                        self.assertTrue(any("Permission denied" in e for e in errs), errs)
                        for err in errs:
                            self.assertNotIn(str(tmp_path), err)

                        if label in ("products_dir", "tool_dir", "releases_v1_dir"):
                            proc = self._run_cli(
                                "--catalog-root", str(cat_dir), "--json", str(manifest_file)
                            )
                            self.assertEqual(proc.returncode, 1)
                            self.assertEqual(proc.stderr, "")
                            payload = json.loads(proc.stdout)
                            self.assertFalse(payload["valid"])
                            self.assertTrue(
                                any("Permission denied" in e for e in payload["results"][0]["errors"])
                            )
                    finally:
                        os.chmod(lock_dir, 0o755)

    def test_d4_reject_compound_vertical_and_3d_crs_codes(self) -> None:
        rejected_codes = (
            "EPSG:5498",  # NAD83 + NAVD88 compound
            "EPSG:6349",  # NAD83(2011) + NAVD88 compound
            "EPSG:7415",  # Amersfoort / RD New + NAP compound
            "EPSG:8750",  # NAD83 / Minnesota North (ftUS) + NAVD88 compound
            "EPSG:4979",  # WGS 84 3D geographic
            "EPSG:4978",  # WGS 84 3D geocentric
            "EPSG:5703",  # NAVD88 vertical-only
            "EPSG:5866",  # MLLW vertical-only
        )
        for field in ("crs", "working_crs"):
            for code in rejected_codes:
                with self.subTest(field=field, rejected_crs=code):
                    m = _minimal_hosted_vector_manifest()
                    m["assets"][0][field] = code
                    errs = validate_manifest(m, catalog_root=REPO_ROOT)
                    self.assertTrue(any("2D horizontal" in e for e in errs), errs)

        for ok_code in ("EPSG:4326", "EPSG:4269", "EPSG:3857", "EPSG:26986", "EPSG:2249"):
            with self.subTest(valid_crs=ok_code):
                m_ok = _minimal_hosted_vector_manifest()
                m_ok["assets"][0]["crs"] = ok_code
                self.assertEqual(validate_manifest(m_ok, catalog_root=REPO_ROOT), [])

        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "compound_crs.manifest.json"
            m_cli = _minimal_hosted_vector_manifest()
            m_cli["assets"][0]["crs"] = "EPSG:5498"
            p.write_text(serialize_manifest(m_cli), encoding="utf-8")
            proc = self._run_cli("--catalog-root", str(REPO_ROOT), "--json", str(p))
            self.assertEqual(proc.returncode, 1)
            self.assertEqual(proc.stderr, "")
            payload = json.loads(proc.stdout)
            self.assertFalse(payload["valid"])
            self.assertTrue(any("2D horizontal" in e for e in payload["results"][0]["errors"]))

    def test_d5_and_o3_float32_nodata_overflow_and_integer_string_nodata(self) -> None:
        # 1. float32 numeric nodata overflow rejected
        for bad_f32 in (1e300, -1e300, 1e39, -1e39, 3.5e38):
            with self.subTest(float32_overflow=bad_f32):
                m = _minimal_numeric_grid_manifest()
                m["assets"][0]["format"] = "float32-grid"
                m["assets"][0]["grid"]["dtype"] = "float32"
                m["assets"][0]["nodata"] = bad_f32
                errs = validate_manifest(m, catalog_root=REPO_ROOT)
                self.assertTrue(any("IEEE-754 float32" in e for e in errs), errs)

        # Valid finite float32 numeric nodata, string "NaN", and null remain accepted
        for ok_f32 in (-9999.0, 3.4e38, -3.4e38, 0.0, "NaN", None):
            with self.subTest(float32_ok=ok_f32):
                m_ok = _minimal_numeric_grid_manifest()
                m_ok["assets"][0]["format"] = "float32-grid"
                m_ok["assets"][0]["grid"]["dtype"] = "float32"
                m_ok["assets"][0]["nodata"] = ok_f32
                self.assertEqual(validate_manifest(m_ok, catalog_root=REPO_ROOT), [])

        # float64 json grid accepts 1e300 and "NaN"
        for ok_f64 in (1e300, "NaN"):
            with self.subTest(float64_ok=ok_f64):
                m_f64 = _minimal_numeric_grid_manifest()
                m_f64["assets"][0]["format"] = "json"
                m_f64["assets"][0]["grid"]["dtype"] = "float64"
                m_f64["assets"][0]["grid"]["byte_order"] = "none"
                m_f64["assets"][0]["nodata"] = ok_f64
                self.assertEqual(validate_manifest(m_f64, catalog_root=REPO_ROOT), [])

        # 2. O3: Integer grid dtypes forbid string nodata (e.g. "NaN")
        for int_dtype in ("int8", "uint8", "int16", "uint16", "int32", "uint32"):
            for bad_str in ("NaN", "-32768"):
                with self.subTest(int_dtype=int_dtype, string_nodata=bad_str):
                    m_int = _minimal_numeric_grid_manifest()
                    m_int["assets"][0]["format"] = "json"
                    m_int["assets"][0]["grid"]["dtype"] = int_dtype
                    m_int["assets"][0]["grid"]["byte_order"] = "none"
                    m_int["assets"][0]["nodata"] = bad_str
                    errs = validate_manifest(m_int, catalog_root=REPO_ROOT)
                    self.assertTrue(any("does not allow string nodata" in e for e in errs), errs)

        # CLI --json rejects both float32 overflow and integer string nodata
        with tempfile.TemporaryDirectory() as tmp:
            p1 = Path(tmp) / "f32_overflow.manifest.json"
            m1 = _minimal_numeric_grid_manifest()
            m1["assets"][0]["format"] = "float32-grid"
            m1["assets"][0]["grid"]["dtype"] = "float32"
            m1["assets"][0]["nodata"] = 1e300
            p1.write_text(serialize_manifest(m1), encoding="utf-8")

            p2 = Path(tmp) / "int16_str_nodata.manifest.json"
            m2 = _minimal_numeric_grid_manifest()
            m2["assets"][0]["nodata"] = "NaN"
            p2.write_text(serialize_manifest(m2), encoding="utf-8")

            proc = self._run_cli("--catalog-root", str(REPO_ROOT), "--json", str(p1), str(p2))
            self.assertEqual(proc.returncode, 1)
            self.assertEqual(proc.stderr, "")
            payload = json.loads(proc.stdout)
            self.assertFalse(payload["valid"])
            self.assertTrue(any("float32" in e for e in payload["results"][0]["errors"]))
            self.assertTrue(any("string nodata" in e for e in payload["results"][1]["errors"]))

    def test_d6_reject_unpaired_utf16_surrogates_in_keys_values_and_urls(self) -> None:
        surrogates = ("\ud800", "\udfff", "\udc00\ud800")

        def assert_no_raw_surrogate(text: str) -> None:
            self.assertFalse(
                any(0xD800 <= ord(ch) <= 0xDFFF for ch in text),
                f"Raw surrogate leaked in output: {text!r}",
            )

        for sur in surrogates:
            cases: list[tuple[str, dict[str, Any]]] = []

            m_url = _minimal_hosted_vector_manifest()
            m_url["assets"][0]["url"] = (
                f"https://maps.example.org/v1/maps/editions/a/2026-12-14.1/file{sur}.pmtiles"
            )
            cases.append(("hosted_url", m_url))

            m_direct = _minimal_direct_imagery_manifest()
            m_direct["assets"][0]["url"] = (
                f"https://tiles.example.org/tiles/{{z}}/{{x}}/{{y}}{sur}.png"
            )
            cases.append(("direct_url", m_direct))

            m_notes = _minimal_hosted_vector_manifest()
            m_notes["notes"] = f"bad surrogate {sur} value"
            cases.append(("notes_value", m_notes))

            m_key = _minimal_hosted_vector_manifest()
            m_key[f"bad_key_{sur}"] = "value"
            cases.append(("root_key", m_key))

            m_nested_key = _minimal_hosted_vector_manifest()
            m_nested_key["assets"][0][f"nested_{sur}"] = 123
            cases.append(("asset_key", m_nested_key))

            for label, manifest in cases:
                with self.subTest(surrogate=repr(sur), case=label):
                    errs = validate_manifest(manifest, catalog_root=REPO_ROOT)
                    self.assertTrue(errs, f"Expected surrogate rejection for {label}")
                    for err in errs:
                        assert_no_raw_surrogate(err)

        # On-disk JSON with \uD800 escape rejected via API & CLI (both human and --json)
        with tempfile.TemporaryDirectory() as tmp:
            p_url = Path(tmp) / "surrogate_url.manifest.json"
            m_disk = _minimal_hosted_vector_manifest()
            m_disk["assets"][0]["url"] = (
                "https://maps.example.org/v1/maps/editions/a/2026-12-14.1/file\ud800.pmtiles"
            )
            # json.dumps with ensure_ascii=True emits literal ASCII \uD800 escape
            p_url.write_text(json.dumps(m_disk, ensure_ascii=True), encoding="utf-8")

            file_errs = validate_manifest_file(p_url, catalog_root=REPO_ROOT)
            self.assertTrue(any("surrogate" in e for e in file_errs), file_errs)
            for err in file_errs:
                assert_no_raw_surrogate(err)

            proc_json = self._run_cli("--catalog-root", str(REPO_ROOT), "--json", str(p_url))
            self.assertEqual(proc_json.returncode, 1)
            self.assertEqual(proc_json.stderr, "")
            assert_no_raw_surrogate(proc_json.stdout)
            payload = json.loads(proc_json.stdout)
            self.assertFalse(payload["valid"])
            self.assertTrue(any("surrogate" in e for e in payload["results"][0]["errors"]))

            proc_human = self._run_cli("--catalog-root", str(REPO_ROOT), str(p_url))
            self.assertEqual(proc_human.returncode, 1)
            assert_no_raw_surrogate(proc_human.stderr)
            assert_no_raw_surrogate(proc_human.stdout)

            # Valid surrogate pair in JSON (\uD83D\uDE00 -> U+1F600) remains accepted
            p_ok = Path(tmp) / "valid_astral.manifest.json"
            m_astral = _minimal_hosted_vector_manifest()
            m_astral["notes"] = "Valid astral symbol \U0001f600"
            p_ok.write_text(json.dumps(m_astral, ensure_ascii=True), encoding="utf-8")
            self.assertEqual(validate_manifest_file(p_ok, catalog_root=REPO_ROOT), [])

    def test_o1_projected_crs_horizontal_unit_cross_check(self) -> None:
        # EPSG:2249 (US survey foot): rejects international foot 'ft', 'm', 'degrees'; accepts 'ftUS' aliases
        for bad_unit in ("ft", "feet", "m", "meters", "degrees"):
            with self.subTest(crs="EPSG:2249", rejected_grid_units=bad_unit):
                m = _minimal_numeric_grid_manifest()
                m["assets"][0]["crs"] = "EPSG:2249"
                m["assets"][0]["grid"]["units"] = bad_unit
                errs = validate_manifest(m, catalog_root=REPO_ROOT)
                self.assertTrue(any("grid.units" in e and "EPSG:2249" in e for e in errs), errs)

        for ok_unit in ("ftUS", "ft_us", "US survey foot"):
            with self.subTest(crs="EPSG:2249", valid_grid_units=ok_unit):
                m = _minimal_numeric_grid_manifest()
                m["assets"][0]["crs"] = "EPSG:2249"
                m["assets"][0]["grid"]["units"] = ok_unit
                self.assertEqual(validate_manifest(m, catalog_root=REPO_ROOT), [])

        # EPSG:26986 and EPSG:3857 (metre): reject 'ft' and 'ftUS'; accept 'm'/'meters'
        for proj_m in ("EPSG:26986", "EPSG:3857"):
            for bad_unit in ("ft", "ftUS"):
                with self.subTest(crs=proj_m, rejected_grid_units=bad_unit):
                    m = _minimal_numeric_grid_manifest()
                    m["assets"][0]["crs"] = proj_m
                    m["assets"][0]["grid"]["units"] = bad_unit
                    errs = validate_manifest(m, catalog_root=REPO_ROOT)
                    self.assertTrue(any("grid.units" in e and proj_m in e for e in errs), errs)

            m_ok = _minimal_numeric_grid_manifest()
            m_ok["assets"][0]["crs"] = proj_m
            m_ok["assets"][0]["grid"]["units"] = "m"
            self.assertEqual(validate_manifest(m_ok, catalog_root=REPO_ROOT), [])

        # EPSG:2913 (international foot): accepts 'ft', rejects 'ftUS'
        m_ft = _minimal_numeric_grid_manifest()
        m_ft["assets"][0]["crs"] = "EPSG:2913"
        m_ft["assets"][0]["grid"]["units"] = "ft"
        self.assertEqual(validate_manifest(m_ft, catalog_root=REPO_ROOT), [])

        m_ft_bad = _minimal_numeric_grid_manifest()
        m_ft_bad["assets"][0]["crs"] = "EPSG:2913"
        m_ft_bad["assets"][0]["grid"]["units"] = "ftUS"
        errs_ft = validate_manifest(m_ft_bad, catalog_root=REPO_ROOT)
        self.assertTrue(any("grid.units" in e and "EPSG:2913" in e for e in errs_ft), errs_ft)

        # Geographic EPSG:4326 with 'degrees' remains accepted
        m_geo = _minimal_numeric_grid_manifest()
        m_geo["assets"][0]["crs"] = "EPSG:4326"
        m_geo["assets"][0]["grid"]["units"] = "degrees"
        self.assertEqual(validate_manifest(m_geo, catalog_root=REPO_ROOT), [])

    def test_o2_programmatic_main_sanitizes_nul_control_and_surrogate_paths(self) -> None:
        import contextlib
        import io
        from maps import validate as maps_validate

        hostile_paths = (
            "bad\x00path.manifest.json",
            "bad\n\x1b[31mpath.manifest.json",
            "bad\udcffpath.manifest.json",
        )
        for bad_path in hostile_paths:
            with self.subTest(human_path=repr(bad_path)):
                out_buf = io.StringIO()
                err_buf = io.StringIO()
                with contextlib.redirect_stdout(out_buf), contextlib.redirect_stderr(err_buf):
                    rc = maps_validate.main([bad_path])
                self.assertEqual(rc, 1)
                self.assertEqual(out_buf.getvalue(), "")
                err_text = err_buf.getvalue()
                self.assertIn("INVALID:", err_text)
                self.assertNotIn("\x00", err_text)
                self.assertNotIn("\x1b", err_text)
                self.assertFalse(any(0xD800 <= ord(ch) <= 0xDFFF for ch in err_text))

        out_json = io.StringIO()
        err_json = io.StringIO()
        with contextlib.redirect_stdout(out_json), contextlib.redirect_stderr(err_json):
            rc_json = maps_validate.main(["--json", "bad\x00path.manifest.json"])
        self.assertEqual(rc_json, 1)
        self.assertEqual(err_json.getvalue(), "")
        json_text = out_json.getvalue()
        self.assertNotIn("\x00", json_text)
        payload = json.loads(json_text)
        self.assertFalse(payload["valid"])
        self.assertTrue(payload["results"][0]["errors"])

    def test_nb_r3_1_private_regex_parity_and_source_hygiene(self) -> None:
        from maps import manifest as maps_manifest

        # Byte-for-byte pattern and flags parity with scripts/catalog/checks.py:PRIVATE.
        self.assertEqual(maps_manifest.PRIVATE.pattern, catalog_checks.PRIVATE.pattern)
        self.assertEqual(maps_manifest.PRIVATE.flags, catalog_checks.PRIVATE.flags)
        self.assertEqual(PRIVATE.pattern, catalog_checks.PRIVATE.pattern)
        self.assertEqual(PRIVATE.flags, catalog_checks.PRIVATE.flags)

        # maps/manifest.py source text must contain zero verbatim private-path/PII tokens
        # and must not import scripts.catalog (preserving pure-stdlib coexistence).
        manifest_src = (REPO_ROOT / "maps" / "manifest.py").read_text(encoding="utf-8")
        self.assertNotIn("scripts.catalog", manifest_src)
        forbidden_source_tokens = (
            "/" + "Users/",
            "/" + "home/",
            "/" + "Volumes/",
            "s" + "sn",
            "social_security" + "_number",
            "owner" + "_name",
            "home" + "_phone",
            "personal" + "_email",
        )
        for token in forbidden_source_tokens:
            with self.subTest(forbidden_source_token=token):
                self.assertNotIn(token, manifest_src)
        self.assertIsNone(
            maps_manifest.PRIVATE.search(manifest_src),
            "maps/manifest.py source text must not self-match PRIVATE",
        )

        # Assembled PRIVATE regex still genuinely matches all private-path, network, secret, and PII classes.
        bs = chr(92)
        positive_samples = (
            "/" + "Users/alice/x",
            "/" + "home/bob/x",
            "/" + "Volumes/drive/x",
            f"C:{bs}Users{bs}alice{bs}chart.tif",
            f"{bs}{bs}fileserver01{bs}share",
            "file" + "://" + "/tmp/private.tif",
            "smb" + "://" + "nas/share/data.tif",
            "https" + "://" + "192." + "168.1.50/tiles",
            "http" + "://" + "10." + "0.0.1/tiles",
            "https" + "://" + "gis." + "internal/tiles",
            "-----BEGIN " + "PRIVATE KEY-----",
            "ghp_" + "A" * 24,
            "api" + "_key" + "=" + "secretValue123",
            "123" + "-45-" + "6789",
            "alice" + "@" + "example.org",
            "s" + "sn",
            "social_security" + "_number",
            "owner" + "_name",
            "home" + "_phone",
            "personal" + "_email",
        )
        for sample in positive_samples:
            with self.subTest(private_sample=sample):
                self.assertIsNotNone(
                    maps_manifest.PRIVATE.search(sample),
                    f"Expected PRIVATE to match {sample!r}",
                )

        # Benign public URLs remain unaffected.
        self.assertIsNone(
            maps_manifest.PRIVATE.search(
                "https://maps.example.org/v1/maps/editions/test/2026-12-16.1/layer.pmtiles"
            )
        )


if __name__ == "__main__":
    unittest.main()
