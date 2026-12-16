"""Release contract, documentation, Node ESM logic, and Playwright WebGL2 tests for #196."""

from __future__ import annotations

import copy
import errno
import functools
import hashlib
import http.server
import importlib.util
import json
import os
import re
import shutil
import socketserver
import subprocess
import tempfile
import threading
import unittest
from datetime import datetime, timezone
from email.utils import format_datetime
from pathlib import Path
from typing import Any

from maps.server import (
    DeliveryConfig,
    MapsDeliveryApp,
    MapsDeliveryHTTPServer,
    build_pmtiles_v3,
)
from maps.storage import (
    BucketZone,
    FilesystemObjectStore,
    PrincipalRole,
    ScopedObjectStore,
)
from maps.validate import validate_manifest
from releases.v1.test_deep_privacy import (
    CONTACT_SECRET_RE,
    LOCAL_PATH_RE,
    NOTION_RE,
    STAFF_FOLDER_RE,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
PREVIEW_DIR = REPO_ROOT / "maps" / "preview"
PREVIEW_MANIFEST_PATH = PREVIEW_DIR / "manifest.json"
RELEASE_DOC_PATH = REPO_ROOT / "docs" / "maps" / "nautical-chart.md"
LOCAL_DIST_ROOT = Path("/tmp/m3_basemap_dist")
LIVE_RAILWAY_BASE = "https://maps-delivery-production.up.railway.app"
LIVE_MANIFEST_EDITION = "2026-12-16.3"
LIVE_MANIFEST_SHA256 = "e5fb706757c2d6a6b82607b292ee2cb8a458c2e8c8ff27fd7dfbd4ee23db8e69"

REQUIRED_V51_ASSET_IDS = (
    "basemap.global",
    "basemap.protomaps-new-england",
    "basemap.nautical-shoals",
    "basemap.nautical-enc-detail",
)

EXACT_MLLW_DATUM = {
    "datum": "MLLW",
    "epoch": "1983-2001",
    "units": "m",
    "positive": "down",
}

EXPECTED_ASSETS: dict[str, dict[str, Any]] = {
    "basemap.global": {
        "edition": "2026-12-16.1",
        "filename": "global-basemap.pmtiles",
        "size_bytes": 1999350,
        "sha256": "1675d35fe186b565e43bce49bac097188df883f57bb205707576b68297925f20",
        "minzoom": 0,
        "maxzoom": 5,
    },
    "basemap.protomaps-new-england": {
        "edition": "2026-12-16.1",
        "filename": "protomaps-new-england.pmtiles",
        "size_bytes": 315022648,
        "sha256": "fe4861d6ed7756e9a91af410606308b40d2a537783b6efb80a27129c9af4f5e4",
        "minzoom": 0,
        "maxzoom": 14,
    },
    "basemap.nautical-shoals": {
        "edition": "2026-12-16.1",
        "filename": "shoals-new-england.pmtiles",
        "size_bytes": 1410617,
        "sha256": "5b345c1bc9577f4bc1ebce13460af04b959b2f187e4e287ae388ebebe1a72abe",
        "minzoom": 0,
        "maxzoom": 9,
    },
    "basemap.nautical-enc-detail": {
        "edition": "2026-12-16.1",
        "filename": "noaa-enc-new-england.pmtiles",
        "size_bytes": 70610812,
        "sha256": "2d3b1598b80fe9037333179a0403a1dc74df02da004c3f6b7d64137c25b807ef",
        "minzoom": 10,
        "maxzoom": 14,
    },
}

_FORBIDDEN_SUBSTRING = "pier" + "keeper"
_PLAYWRIGHT_AVAILABLE = importlib.util.find_spec("playwright") is not None
_NODE_AVAILABLE = shutil.which("node") is not None


class _QuietTCPServer(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True

    def handle_error(self, request: Any, client_address: Any) -> None:
        return


class _QuietStaticHandler(http.server.SimpleHTTPRequestHandler):
    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        return


def _start_static_server(directory: Path) -> tuple[_QuietTCPServer, threading.Thread, str]:
    handler = functools.partial(_QuietStaticHandler, directory=str(directory))
    httpd = _QuietTCPServer(("127.0.0.1", 0), handler)
    port = int(httpd.server_address[1])
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    return httpd, thread, f"http://127.0.0.1:{port}"


def _sample_canvas_stats(page: Any) -> dict[str, Any]:
    return page.evaluate(
        """() => {
            const c = document.querySelector('#map canvas');
            if (!c || c.width === 0 || c.height === 0) {
                return { width: 0, height: 0, unique_colors: 0, checksum: 0, rendered_layers: [] };
            }
            const probe = document.createElement('canvas');
            probe.width = 64;
            probe.height = 64;
            const ctx = probe.getContext('2d');
            ctx.drawImage(c, 0, 0, 64, 64);
            const data = ctx.getImageData(0, 0, 64, 64).data;
            const colors = new Set();
            let checksum = 0;
            for (let i = 0; i < data.length; i += 4) {
                colors.add((data[i] << 16) | (data[i + 1] << 8) | data[i + 2]);
                checksum += data[i] + data[i + 1] + data[i + 2];
            }
            const feats = window.__map ? window.__map.queryRenderedFeatures() : [];
            const layers = [...new Set(feats.map((f) => f.layer.id))].sort();
            return {
                width: c.width,
                height: c.height,
                unique_colors: colors.size,
                checksum,
                rendered_layers: layers,
            };
        }"""
    )


def _jump_and_wait_idle(page: Any, lon: float, lat: float, zoom: float, timeout_ms: int = 25000) -> None:
    page.evaluate(
        """([lon, lat, zoom]) => {
            window.__previewIdle = false;
            window.__map.once('idle', () => {
                window.__previewIdle = true;
            });
            window.__map.jumpTo({ center: [lon, lat], zoom });
        }""",
        [lon, lat, zoom],
    )
    page.wait_for_function("() => window.__previewIdle === true", timeout=timeout_ms)


class BasemapsReleaseContractTests(unittest.TestCase):
    """Offline static, schema, privacy, and Node ESM logic tests for #196."""

    def test_preview_manifest_validates_against_schema_and_catalog(self) -> None:
        self.assertTrue(PREVIEW_MANIFEST_PATH.is_file(), "maps/preview/manifest.json must exist")
        raw_text = PREVIEW_MANIFEST_PATH.read_text(encoding="utf-8")
        self.assertNotIn(_FORBIDDEN_SUBSTRING, raw_text.lower())

        manifest = json.loads(raw_text)
        errors = validate_manifest(manifest, catalog_root=REPO_ROOT)
        self.assertEqual(errors, [], f"Preview manifest validation failed: {errors}")

        self.assertEqual(manifest["schema_version"], 1)
        self.assertEqual(manifest["manifest_id"], "ptown-maps")
        self.assertEqual(manifest["edition"], LIVE_MANIFEST_EDITION)
        self.assertEqual(manifest["status"], "published")

        by_id = {asset["id"]: asset for asset in manifest["assets"]}
        self.assertEqual(set(by_id.keys()), set(REQUIRED_V51_ASSET_IDS))

        for asset_id, expected in EXPECTED_ASSETS.items():
            asset = by_id[asset_id]
            self.assertEqual(asset["edition"], expected["edition"])
            self.assertEqual(asset["sha256"], expected["sha256"])
            self.assertEqual(asset["size_bytes"], expected["size_bytes"])
            self.assertEqual(asset["minzoom"], expected["minzoom"])
            self.assertEqual(asset["maxzoom"], expected["maxzoom"])
            self.assertEqual(asset["delivery_mode"], "hosted")
            self.assertEqual(
                asset["url"],
                f"{LIVE_RAILWAY_BASE}/v1/maps/editions/{asset_id}/{expected['edition']}/{expected['filename']}",
            )
            self.assertIn("not for navigation", asset["rights"]["display_warning"].lower())

        # Exact 4-key MLLW vertical_datum on both ENC archives; omitted on unitless basemaps.
        self.assertEqual(by_id["basemap.nautical-shoals"]["vertical_datum"], EXACT_MLLW_DATUM)
        self.assertEqual(by_id["basemap.nautical-enc-detail"]["vertical_datum"], EXACT_MLLW_DATUM)
        self.assertNotIn("vertical_datum", by_id["basemap.global"])
        self.assertNotIn("vertical_datum", by_id["basemap.protomaps-new-england"])

        # Exact z9 -> z10 zero-gap, zero-overlap handoff.
        self.assertEqual(
            by_id["basemap.nautical-enc-detail"]["minzoom"] - by_id["basemap.nautical-shoals"]["maxzoom"],
            1,
        )

        # Verify byte-level asset consistency with the merged #193-#195 builder manifests.
        builder_manifests = (
            REPO_ROOT / "maps" / "builders" / "global_basemap" / "manifest.json",
            REPO_ROOT / "maps" / "builders" / "protomaps_ne" / "manifest.json",
            REPO_ROOT / "maps" / "builders" / "noaa_enc" / "manifest.json",
        )
        builder_assets: dict[str, dict[str, Any]] = {}
        for path in builder_manifests:
            doc = json.loads(path.read_text(encoding="utf-8"))
            for item in doc["assets"]:
                builder_assets[item["id"]] = item
        for asset_id in REQUIRED_V51_ASSET_IDS:
            self.assertEqual(by_id[asset_id]["url"], builder_assets[asset_id]["url"])
            self.assertEqual(by_id[asset_id]["sha256"], builder_assets[asset_id]["sha256"])
            self.assertEqual(by_id[asset_id]["size_bytes"], builder_assets[asset_id]["size_bytes"])

    def test_preview_files_hygiene_and_static_contract(self) -> None:
        required_files = ("index.html", "preview.mjs", "preview.css", "manifest.json", "README.md")
        for filename in required_files:
            path = PREVIEW_DIR / filename
            self.assertTrue(path.is_file(), f"Missing required preview file: {path}")
            self.assertLessEqual(path.stat().st_size, 5 * 1024 * 1024)
            text = path.read_text(encoding="utf-8")
            self.assertNotIn(_FORBIDDEN_SUBSTRING, text.lower(), f"Forbidden reference in {filename}")

        html = (PREVIEW_DIR / "index.html").read_text(encoding="utf-8")
        js = (PREVIEW_DIR / "preview.mjs").read_text(encoding="utf-8")

        self.assertIn('data-unit="ft"', html)
        self.assertIn('data-unit="m"', html)
        self.assertIn('aria-pressed="true"', html)
        self.assertIn("Not for navigation", html)
        self.assertIn("Natural Earth", html)
        self.assertIn("OpenStreetMap", html)
        self.assertIn("Protomaps", html)
        self.assertIn("NOAA", html)
        self.assertIn("maplibre-gl@5.1.0", html)
        self.assertIn("pmtiles@4.2.1", html)

        self.assertIn("M_TO_FT = 3.28084", js)
        self.assertIn("preserveDrawingBuffer: true", js)
        self.assertIn("antialias: false", js)
        self.assertIn("canvasContextAttributes", js)
        self.assertIn('querySelectorAll("button[data-unit]")', js)
        self.assertIn('credentials: "omit"', js)
        self.assertIn("manifest_path", js)
        self.assertIn("manifest_url", js)
        self.assertIn("manifest_key", js)
        self.assertNotIn("setInterval(", js)

        if _NODE_AVAILABLE:
            proc = subprocess.run(
                ["node", "--check", str(PREVIEW_DIR / "preview.mjs")],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(proc.returncode, 0, f"node --check failed: {proc.stderr}")

    @unittest.skipUnless(_NODE_AVAILABLE, "node CLI unavailable")
    def test_preview_esm_pure_logic_in_node(self) -> None:
        module_uri = (PREVIEW_DIR / "preview.mjs").as_uri()
        script = f"""
import assert from "node:assert/strict";
import http from "node:http";
import {{
  DEFAULT_VIEW,
  M_TO_FT,
  parseViewFromLocation,
  buildGraticule,
  depthValueExpression,
  noaaSoundingTextField,
  noaaContourTextField,
  noaaDredgedTextField,
  noaaSeabedTextField,
  resolveBasemapManifest,
  buildTidelineStyle,
}} from {json.dumps(module_uri)};

assert.equal(M_TO_FT, 3.28084);

// Query + hash parsing + unknown ?style= ignored cleanly
const v1 = parseViewFromLocation({{ search: "?lat=42.051&lon=-70.1843&z=14&style=satellite&unit=m", hash: "#4/42/-45" }});
assert.equal(v1.view.lat, 42.051);
assert.equal(v1.view.lon, -70.1843);
assert.equal(v1.view.zoom, 14);
assert.equal(v1.unit, "m");

const v2 = parseViewFromLocation({{ search: "?lat=notanumber&z=99", hash: "#8/41.90/-70.30" }});
assert.equal(v2.view.lat, 41.9);
assert.equal(v2.view.lon, -70.3);
assert.equal(v2.view.zoom, 18);

// Whitespace-only query params fall back to defaults instead of (0, 0, z0), and empty lon=/z= fall through to lng=/zoom=
const vBlank = parseViewFromLocation({{ search: "?lat=%20&lon=%20&z=%20", hash: "" }});
assert.deepEqual(vBlank.view, DEFAULT_VIEW);
const vAlias = parseViewFromLocation({{ search: "?lon=&lng=-70.25&z=%20&zoom=9", hash: "" }});
assert.equal(vAlias.view.lon, -70.25);
assert.equal(vAlias.view.zoom, 9);
assert.equal(vAlias.view.lat, DEFAULT_VIEW.lat);
const vZero = parseViewFromLocation({{ search: "?lat=0&lon=0&z=0", hash: "" }});
assert.deepEqual(vZero.view, {{ lat: 0, lon: 0, zoom: 0 }});

// Graticule generation and antimeridian meridian longitude wrapping mod 360
const grat = buildGraticule({{ west: -70.4, south: 41.8, east: -70.0, north: 42.2 }}, 12);
assert.equal(grat.type, "FeatureCollection");
assert.ok(grat.features.length > 0);
assert.ok(grat.features.some((f) => f.properties.kind === "line"));
assert.ok(grat.features.some((f) => f.properties.kind === "label" && f.properties.label.includes("W")));

const wrappedGrat = buildGraticule({{ west: 175, south: 15, east: 190, north: 25 }}, 4);
const meridianLabels = wrappedGrat.features
  .filter((f) => f.properties.kind === "label" && f.properties.axis === "meridian")
  .map((f) => f.properties.label);
assert.ok(meridianLabels.includes("180°"), `Expected 180° label in ${{JSON.stringify(meridianLabels)}}`);
assert.ok(meridianLabels.includes("175°W"), `Expected wrapped 175°W label in ${{JSON.stringify(meridianLabels)}}`);
assert.ok(!meridianLabels.some((lbl) => lbl.startsWith("185°")), `Unwrapped meridian leaked: ${{JSON.stringify(meridianLabels)}}`);

// Unit expressions
assert.ok(JSON.stringify(noaaContourTextField("ft")).includes("3.28084"));
assert.ok(JSON.stringify(noaaContourTextField("ft")).includes(" ft"));
assert.ok(!JSON.stringify(noaaContourTextField("m")).includes("3.28084"));
assert.ok(JSON.stringify(noaaContourTextField("m")).includes(" m"));
assert.ok(JSON.stringify(noaaSoundingTextField("ft")).includes("3.28084"));
assert.ok(JSON.stringify(noaaDredgedTextField("m")).includes(" m"));
assert.ok(JSON.stringify(noaaSeabedTextField()).includes('"S"'));
assert.ok(JSON.stringify(noaaSeabedTextField()).includes('"M"'));
assert.ok(JSON.stringify(noaaSeabedTextField()).includes('"R"'));

// Tideline style layering, zoom handoff, and missing-DRVAL2 deep-water fallback expression
const assets = {{
  global: {{ resolvedUrl: "https://example.test/global.pmtiles", bounds: [-180, -85.0511, 180, 85.0511], minzoom: 0, maxzoom: 5, rights: {{ attribution: "Natural Earth" }} }},
  protomaps: {{ resolvedUrl: "https://example.test/ne.pmtiles", bounds: [-74, 40.5, -66.5, 47.6], minzoom: 0, maxzoom: 14, rights: {{ attribution: "OSM" }} }},
  shoals: {{ resolvedUrl: "https://example.test/shoals.pmtiles", bounds: [-74, 40.5, -66.5, 47.6], minzoom: 0, maxzoom: 9, rights: {{ attribution: "NOAA" }} }},
  noaa: {{ resolvedUrl: "https://example.test/noaa.pmtiles", bounds: [-74, 40.5, -66.5, 47.6], minzoom: 10, maxzoom: 14, rights: {{ attribution: "NOAA" }} }},
}};
const style = buildTidelineStyle(assets, "ft");
assert.deepEqual(style.sources.protomaps.bounds, [-74, 40.5, -66.5, 47.6]);
assert.deepEqual(style.sources.shoals.bounds, [-74, 40.5, -66.5, 47.6]);
assert.deepEqual(style.sources.noaa.bounds, [-74, 40.5, -66.5, 47.6]);
const idxShoals = style.layers.findIndex((l) => l.id === "chart-shoals");
const idxDepare = style.layers.findIndex((l) => l.id === "chart-noaa-depare");
const idxLand = style.layers.findIndex((l) => l.id === "chart-land");
assert.ok(idxShoals >= 0 && idxDepare > idxShoals && idxLand > idxDepare);
assert.equal(style.layers[idxShoals].maxzoom, 10);
assert.equal(style.layers[idxDepare].minzoom, 10);
assert.equal(style.layers[idxDepare].maxzoom, undefined);
assert.equal(style.layers[idxLand].maxzoom, undefined);
assert.deepEqual(
  style.layers[idxDepare].paint["fill-color"][1],
  ["to-number", ["coalesce", ["get", "DRVAL2"], 999], 999],
);

// Hardened pointer resolution: reject cross-origin and traversal manifest_path / manifest_key before any 2nd fetch
const validManifest = {{
  schema_version: 1,
  edition: "2026-12-16.3",
  assets: [
    {{ id: "basemap.global", url: "https://example.test/global.pmtiles", minzoom: 0, maxzoom: 5 }},
    {{ id: "basemap.protomaps-new-england", url: "https://example.test/ne.pmtiles", minzoom: 0, maxzoom: 14 }},
    {{ id: "basemap.nautical-shoals", url: "https://example.test/shoals.pmtiles", minzoom: 0, maxzoom: 9 }},
    {{ id: "basemap.nautical-enc-detail", url: "https://example.test/noaa.pmtiles", minzoom: 10, maxzoom: 14 }},
  ],
}};

const pointerCases = new Map([
  ["/ptr/proto-rel", {{ manifest_path: "//evil.test/manifest.json" }}],
  ["/ptr/abs-url", {{ manifest_path: "https://evil.test/manifest.json" }}],
  ["/ptr/path-dotdot", {{ manifest_path: "/v1/maps/../../restricted/secret.json" }}],
  ["/ptr/path-enc-dotdot", {{ manifest_path: "/v1/maps/%2e%2e/restricted/secret.json" }}],
  ["/ptr/path-backslash", {{ manifest_path: "/v1/maps\\\\..\\\\restricted\\\\secret.json" }}],
  ["/ptr/path-empty", {{ manifest_path: "   " }}],
  ["/ptr/key-dotdot", {{ manifest_key: "../../restricted/secret.json" }}],
  ["/ptr/key-candidates", {{ manifest_key: "../candidates/builds/b1/manifest.json" }}],
  ["/ptr/key-enc-dotdot", {{ manifest_key: "%2e%2e/restricted/secret.json" }}],
  ["/ptr/key-scheme", {{ manifest_key: "https://evil.test/manifest.json" }}],
  ["/ptr/key-empty", {{ manifest_key: "   " }}],
  ["/ptr/valid-path", {{ manifest_path: "/v1/maps/manifests/2026-12-16.3/manifest.json" }}],
  ["/ptr/valid-key", {{ manifest_key: "manifests/2026-12-16.3/manifest.json" }}],
  ["/ptr/valid-key-slash", {{ manifest_key: "/manifests/2026-12-16.3/manifest.json" }}],
]);

let requestLog = [];
const server = http.createServer((req, res) => {{
  requestLog.push(req.url);
  if (req.url === "/v1/maps/manifests/2026-12-16.3/manifest.json") {{
    res.writeHead(200, {{ "Content-Type": "application/json" }});
    res.end(JSON.stringify(validManifest));
    return;
  }}
  if (pointerCases.has(req.url)) {{
    res.writeHead(200, {{ "Content-Type": "application/json" }});
    res.end(JSON.stringify(pointerCases.get(req.url)));
    return;
  }}
  res.writeHead(404, {{ "Content-Type": "application/json" }});
  res.end(JSON.stringify({{ error: "not found" }}));
}});

await new Promise((resolve) => server.listen(0, "127.0.0.1", resolve));
try {{
  const addr = server.address();
  const baseUrl = `http://127.0.0.1:${{addr.port}}`;

  for (const badRoute of [
    "/ptr/proto-rel",
    "/ptr/abs-url",
    "/ptr/path-dotdot",
    "/ptr/path-enc-dotdot",
    "/ptr/path-backslash",
    "/ptr/path-empty",
    "/ptr/key-dotdot",
    "/ptr/key-candidates",
    "/ptr/key-enc-dotdot",
    "/ptr/key-scheme",
    "/ptr/key-empty",
  ]) {{
    requestLog = [];
    await assert.rejects(
      () => resolveBasemapManifest(`${{baseUrl}}${{badRoute}}`, `${{baseUrl}}/`),
      /manifest_(path|key)/i,
      `Expected rejection for ${{badRoute}}`,
    );
    assert.deepEqual(
      requestLog,
      [badRoute],
      `Must reject ${{badRoute}} before issuing any follow-up fetch (saw ${{JSON.stringify(requestLog)}})`,
    );
  }}

  for (const goodRoute of ["/ptr/valid-path", "/ptr/valid-key", "/ptr/valid-key-slash"]) {{
    requestLog = [];
    const resolved = await resolveBasemapManifest(`${{baseUrl}}${{goodRoute}}`, `${{baseUrl}}/`);
    assert.equal(resolved.manifestUrl, `${{baseUrl}}/v1/maps/manifests/2026-12-16.3/manifest.json`);
    assert.equal(Object.keys(resolved.assets).length, 4);
    assert.deepEqual(requestLog, [goodRoute, "/v1/maps/manifests/2026-12-16.3/manifest.json"]);
  }}
}} finally {{
  await new Promise((resolve) => server.close(resolve));
}}
"""
        proc = subprocess.run(
            ["node", "--input-type=module", "-e", script],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, f"Node ESM logic check failed:\n{proc.stderr}")

    def test_release_documentation_completeness_and_deep_privacy(self) -> None:
        self.assertTrue(RELEASE_DOC_PATH.is_file(), "docs/maps/nautical-chart.md must exist")
        doc = RELEASE_DOC_PATH.read_text(encoding="utf-8")
        self.assertNotIn(_FORBIDDEN_SUBSTRING, doc.lower())

        required_tokens = [
            "Not for navigation",
            LIVE_MANIFEST_EDITION,
            LIVE_MANIFEST_SHA256,
            f"{LIVE_RAILWAY_BASE}/v1/maps/manifests/{LIVE_MANIFEST_EDITION}/manifest.json",
            "Natural Earth",
            "ODbL-1.0",
            "OpenStreetMap",
            "NOAA Office of Coast Survey",
            "US5BOSDB",
            "DSPM_SDAT",
            "MLLW",
            "1983-2001",
            "3.28084",
            "249,301",
            "99.94%",
            "$4.84",
            "2026-12-16.4",
            "47.00s",
            "rollback_published_s3",
            "404",
            "503",
            "416",
            "z4",
            "z8",
            "z10",
            "z12",
            "z14",
            "z16.5",
            "Known Limitations",
        ]
        for asset in EXPECTED_ASSETS.values():
            required_tokens.append(asset["sha256"])

        for token in required_tokens:
            self.assertIn(token, doc, f"docs/maps/nautical-chart.md missing required evidence token: {token!r}")

        # Verify zero deep-privacy regex violations across docs/maps/nautical-chart.md and maps/preview/*.
        checks = (
            ("staff_folder", STAFF_FOLDER_RE),
            ("notion_url", NOTION_RE),
            ("local_path", LOCAL_PATH_RE),
            ("contact_or_secret", CONTACT_SECRET_RE),
        )
        scan_paths = [RELEASE_DOC_PATH, *sorted(PREVIEW_DIR.glob("*"))]
        violations: list[str] = []
        for path in scan_paths:
            if not path.is_file():
                continue
            rel = str(path.relative_to(REPO_ROOT))
            for lineno, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
                for label, pattern in checks:
                    match = pattern.search(line)
                    if match:
                        violations.append(f"{rel}:{lineno} [{label}] {match.group(0)!r}")
        self.assertEqual(violations, [], "Deep privacy violations detected:\n" + "\n".join(violations))


@unittest.skipUnless(_PLAYWRIGHT_AVAILABLE, "playwright is not installed in this Python environment")
class BasemapsPreviewPlaywrightTests(unittest.TestCase):
    """Genuine headless Chromium WebGL2 tests against local MapsDeliveryHTTPServer and live Railway."""

    _playwright: Any = None
    _browser: Any = None
    _preview_httpd: _QuietTCPServer | None = None
    _preview_base_url: str = ""

    @classmethod
    def setUpClass(cls) -> None:
        from playwright.sync_api import sync_playwright

        cls._preview_httpd, _, cls._preview_base_url = _start_static_server(PREVIEW_DIR)
        cls._playwright = sync_playwright().start()
        cls._browser = cls._playwright.chromium.launch(
            headless=True,
            args=[
                "--use-gl=angle",
                "--use-angle=swiftshader",
                "--enable-webgl",
                "--ignore-gpu-blocklist",
            ],
        )

    @classmethod
    def tearDownClass(cls) -> None:
        if cls._browser is not None:
            cls._browser.close()
            cls._browser = None
        if cls._playwright is not None:
            cls._playwright.stop()
            cls._playwright = None
        if cls._preview_httpd is not None:
            cls._preview_httpd.shutdown()
            cls._preview_httpd.server_close()
            cls._preview_httpd = None

    def _new_page(self) -> tuple[Any, Any]:
        ctx = self._browser.new_context(viewport={"width": 1280, "height": 800})
        page = ctx.new_page()
        return ctx, page

    def test_local_delivery_server_current_pointer_and_forward_compatibility(self) -> None:
        """Serve real PMTiles through read-only MapsDeliveryHTTPServer + current.json pointer + extra M4 asset."""
        use_local_dist = all(
            (LOCAL_DIST_ROOT / "editions" / asset_id / meta["edition"] / meta["filename"]).is_file()
            for asset_id, meta in EXPECTED_ASSETS.items()
        )
        local_meta_existed_before = (LOCAL_DIST_ROOT / "._meta").exists()
        tmp_dir_ctx = tempfile.TemporaryDirectory(prefix="m3_release_local_")
        tmp_root = Path(tmp_dir_ctx.name)
        delivery_server: MapsDeliveryHTTPServer | None = None
        manifest_httpd: _QuietTCPServer | None = None
        ctx = None
        try:
            # Stage all archives inside tmp_root (never point FilesystemObjectStore at LOCAL_DIST_ROOT)
            # and pre-write matching ._meta sidecars so HEAD/Range reads stay O(1) without re-hashing.
            store_root = tmp_root / "published"
            if use_local_dist:
                for asset_id, meta in EXPECTED_ASSETS.items():
                    src_path = (
                        LOCAL_DIST_ROOT / "editions" / asset_id / meta["edition"] / meta["filename"]
                    )
                    dst_path = (
                        store_root / "editions" / asset_id / meta["edition"] / meta["filename"]
                    )
                    dst_path.parent.mkdir(parents=True, exist_ok=True)
                    try:
                        os.link(src_path, dst_path)
                    except OSError as exc:
                        if exc.errno in (errno.EXDEV, errno.EPERM):
                            shutil.copy2(src_path, dst_path)
                        else:
                            raise
                    stat = src_path.stat()
                    last_modified = format_datetime(
                        datetime.fromtimestamp(stat.st_mtime, tz=timezone.utc),
                        usegmt=True,
                    )
                    meta_path = (
                        store_root
                        / "._meta"
                        / "editions"
                        / asset_id
                        / meta["edition"]
                        / f"{meta['filename']}.meta.json"
                    )
                    meta_path.parent.mkdir(parents=True, exist_ok=True)
                    meta_path.write_text(
                        json.dumps(
                            {
                                "etag": f'"{meta["sha256"]}"',
                                "content_type": "application/vnd.pmtiles",
                                "last_modified": last_modified,
                                "metadata": {"sha256": meta["sha256"]},
                            },
                            sort_keys=True,
                        ),
                        encoding="utf-8",
                    )
            else:
                empty_mvt = b""
                for asset_id, meta in EXPECTED_ASSETS.items():
                    archive_path = (
                        store_root / "editions" / asset_id / meta["edition"] / meta["filename"]
                    )
                    archive_path.parent.mkdir(parents=True, exist_ok=True)
                    z0 = meta["minzoom"]
                    pm_bytes = build_pmtiles_v3(
                        {(z0, 0, 0): empty_mvt},
                        min_zoom=meta["minzoom"],
                        max_zoom=meta["maxzoom"],
                        metadata={"name": asset_id},
                    )
                    archive_path.write_bytes(pm_bytes)
                    digest = hashlib.sha256(pm_bytes).hexdigest()
                    stat = archive_path.stat()
                    last_modified = format_datetime(
                        datetime.fromtimestamp(stat.st_mtime, tz=timezone.utc),
                        usegmt=True,
                    )
                    meta_path = (
                        store_root
                        / "._meta"
                        / "editions"
                        / asset_id
                        / meta["edition"]
                        / f"{meta['filename']}.meta.json"
                    )
                    meta_path.parent.mkdir(parents=True, exist_ok=True)
                    meta_path.write_text(
                        json.dumps(
                            {
                                "etag": f'"{digest}"',
                                "content_type": "application/vnd.pmtiles",
                                "last_modified": last_modified,
                                "metadata": {"sha256": digest},
                            },
                            sort_keys=True,
                        ),
                        encoding="utf-8",
                    )

            fs_store = FilesystemObjectStore(store_root, zone=BucketZone.PUBLISHED)
            scoped_store = ScopedObjectStore(
                fs_store,
                role=PrincipalRole.DELIVERY,
                zone=BucketZone.PUBLISHED,
            )
            config = DeliveryConfig(host="127.0.0.1", port=8080, env="development")
            app = MapsDeliveryApp(scoped_store, config)
            delivery_server = MapsDeliveryHTTPServer(app, host="127.0.0.1", port=0)
            threading.Thread(target=delivery_server.serve_forever, daemon=True).start()

            # Build a combined manifest pointing at the local MapsDeliveryHTTPServer plus an extra future asset.
            manifest_dir = tmp_root / "preview_site"
            shutil.copytree(PREVIEW_DIR, manifest_dir)
            local_manifest = copy.deepcopy(json.loads(PREVIEW_MANIFEST_PATH.read_text(encoding="utf-8")))
            for asset in local_manifest["assets"]:
                meta = EXPECTED_ASSETS[asset["id"]]
                asset["url"] = (
                    f"{delivery_server.base_url}/v1/maps/editions/"
                    f"{asset['id']}/{meta['edition']}/{meta['filename']}"
                )
            # Add a forward-compatibility extra asset (like a future M4 layer) that preview must ignore cleanly.
            extra_asset = copy.deepcopy(local_manifest["assets"][0])
            extra_asset["id"] = "buildings.provincetown"
            local_manifest["assets"].append(extra_asset)

            (manifest_dir / "local-manifest.json").write_text(
                json.dumps(local_manifest), encoding="utf-8"
            )
            (manifest_dir / "local-current.json").write_text(
                json.dumps({"schema_version": 1, "edition": LIVE_MANIFEST_EDITION, "manifest_path": "/local-manifest.json"}),
                encoding="utf-8",
            )
            manifest_httpd, _, site_base = _start_static_server(manifest_dir)

            ctx, page = self._new_page()
            page_errors: list[str] = []
            console_errors: list[str] = []
            local_206: list[str] = []
            page.on("pageerror", lambda err: page_errors.append(str(err)))
            page.on(
                "console",
                lambda msg: console_errors.append(msg.text) if msg.type == "error" else None,
            )
            page.on(
                "response",
                lambda resp: local_206.append(resp.url)
                if resp.status == 206 and resp.url.startswith(delivery_server.base_url)
                else None,
            )

            page.goto(f"{site_base}/index.html?manifest=./local-current.json", wait_until="networkidle", timeout=45000)
            page.wait_for_function("() => window.__map && window.__map.loaded()", timeout=60000)
            page.wait_for_timeout(400)

            self.assertEqual(page_errors, [], f"Uncaught page errors: {page_errors}")
            self.assertEqual(console_errors, [], f"Console errors: {console_errors}")
            self.assertGreaterEqual(len(local_206), 1, "Expected HTTP 206 responses from local MapsDeliveryHTTPServer")
            self.assertEqual(fs_store.full_reads, 0, "PMTiles must be served via partial Range reads, not full reads")
            self.assertGreaterEqual(fs_store.range_reads, 1)
            self.assertLess(fs_store.bytes_read, 10 * 1024 * 1024, "Expected bounded O(1) partial reads")
            if not local_meta_existed_before:
                self.assertFalse(
                    (LOCAL_DIST_ROOT / "._meta").exists(),
                    "Test must never write ._meta into read-only /tmp/m3_basemap_dist",
                )
            stats = _sample_canvas_stats(page)
            self.assertGreater(stats["width"], 0)
            self.assertGreater(stats["checksum"], 0)
            if use_local_dist:
                self.assertGreaterEqual(stats["unique_colors"], 20)
                self.assertIn("chart-noaa-depare", stats["rendered_layers"])
                self.assertIn("chart-land", stats["rendered_layers"])

            # Verify preset sync on explicit query URL load (?lat=42.0510&lon=-70.1843&z=14 -> macmillan-pier active).
            page.goto(
                f"{site_base}/index.html?manifest=./local-current.json&lat=42.0510&lon=-70.1843&z=14",
                wait_until="networkidle",
                timeout=45000,
            )
            page.wait_for_function("() => window.__map && window.__map.loaded()", timeout=60000)
            preset_sync = page.evaluate(
                """() => {
                    const active = [...document.querySelectorAll('button[data-preset].active')].map((b) => b.dataset.preset);
                    const current = [...document.querySelectorAll('button[data-preset][aria-current]')].map((b) => b.dataset.preset);
                    return { active, current };
                }"""
            )
            self.assertEqual(preset_sync["active"], ["macmillan-pier"])
            self.assertEqual(preset_sync["current"], ["macmillan-pier"])
        finally:
            if ctx is not None:
                ctx.close()
            if manifest_httpd is not None:
                manifest_httpd.shutdown()
                manifest_httpd.server_close()
            if delivery_server is not None:
                delivery_server.shutdown()
                delivery_server.server_close()
            tmp_dir_ctx.cleanup()

    def test_live_railway_signed_out_zoom_walk_unit_toggle_and_outside_ne_pan(self) -> None:
        """Verify live Railway HTTP 206 rendering, zoom transitions, ft<->m zero-refetch toggle, and outside-NE pan."""
        ctx, page = self._new_page()
        try:
            page_errors: list[str] = []
            console_errors: list[str] = []
            all_requests: list[str] = []
            pmtiles_206_urls: list[str] = []

            page.on("pageerror", lambda err: page_errors.append(str(err)))
            page.on(
                "console",
                lambda msg: console_errors.append(msg.text) if msg.type == "error" else None,
            )
            page.on("request", lambda req: all_requests.append(req.url))
            page.on(
                "response",
                lambda resp: pmtiles_206_urls.append(resp.url)
                if resp.status == 206 and ".pmtiles" in resp.url
                else None,
            )

            # Load using the live Railway current.json pointer to prove end-to-end live pointer + CORS resolution.
            live_pointer_url = f"{LIVE_RAILWAY_BASE}/v1/maps/manifests/current.json"
            page.goto(
                f"{self._preview_base_url}/index.html?manifest={live_pointer_url}&style=ignored_param",
                wait_until="networkidle",
                timeout=45000,
            )
            page.wait_for_function("() => window.__map && window.__map.loaded()", timeout=60000)
            page.wait_for_timeout(400)

            self.assertEqual(page_errors, [], f"Uncaught page errors: {page_errors}")
            self.assertEqual(console_errors, [], f"Console errors: {console_errors}")
            self.assertGreaterEqual(len(pmtiles_206_urls), 4, "Expected live HTTP 206 PMTiles Range reads")
            self.assertEqual(
                [u for u in all_requests if _FORBIDDEN_SUBSTRING in u.lower()],
                [],
                "Preview must make zero forbidden external harbor-app calls",
            )

            # Always-visible safety warning & attribution check.
            warning_text = page.locator("[data-testid='not-for-navigation']").inner_text()
            self.assertIn("not for navigation", warning_text.lower())
            attr_text = page.locator("[data-testid='chart-attribution']").inner_text()
            self.assertIn("natural earth", attr_text.lower())
            self.assertIn("openstreetmap", attr_text.lower())
            self.assertIn("noaa", attr_text.lower())

            # Full zoom walk: Atlantic (z4) -> Cape Cod Bay (z8) -> Handoff (z10) -> Harbor (z12) -> Pier (z14) -> Overzoom (z16.5).
            walk = [
                ("z4", -45.0, 42.0, 4.0),
                ("z8", -70.30, 41.90, 8.0),
                ("z10", -70.1846, 42.0509, 10.0),
                ("z12", -70.1846, 42.0509, 12.0),
                ("z14", -70.1843, 42.0510, 14.0),
                ("z16_5", -70.1843, 42.0510, 16.5),
            ]
            stats_by_view: dict[str, dict[str, Any]] = {}
            for label, lon, lat, zoom in walk:
                _jump_and_wait_idle(page, lon, lat, zoom)
                page.wait_for_timeout(200)
                stats = _sample_canvas_stats(page)
                stats_by_view[label] = stats
                self.assertGreaterEqual(
                    stats["unique_colors"],
                    20,
                    f"Expected non-blank Tideline WebGL2 canvas at {label}, got {stats}",
                )
                self.assertGreater(stats["checksum"], 0)

            # Distinct renders across zoom transitions.
            checksums = {v["checksum"] for v in stats_by_view.values()}
            self.assertGreaterEqual(len(checksums), 5, f"Expected distinct canvases across zooms: {stats_by_view}")

            # Exact z9 -> z10 zero-gap, zero-overlap handoff.
            self.assertIn("chart-shoals", stats_by_view["z8"]["rendered_layers"])
            self.assertNotIn("chart-noaa-depare", stats_by_view["z8"]["rendered_layers"])
            self.assertNotIn("chart-shoals", stats_by_view["z10"]["rendered_layers"])
            self.assertIn("chart-noaa-depare", stats_by_view["z10"]["rendered_layers"])
            self.assertIn("chart-noaa-soundings", stats_by_view["z12"]["rendered_layers"])
            self.assertIn("chart-noaa-depcnt-labels", stats_by_view["z12"]["rendered_layers"])
            self.assertIn("chart-land", stats_by_view["z16_5"]["rendered_layers"])
            self.assertIn("chart-noaa-depare", stats_by_view["z16_5"]["rendered_layers"])

            # Client-side ft <-> m unit toggle must cause ZERO additional .pmtiles requests,
            # never pollute <html> with aria-pressed/class="active", and never bind clicks onto <html>.
            html_hygiene = page.evaluate(
                """() => ({
                    ariaPressed: document.documentElement.getAttribute('aria-pressed'),
                    hasActiveClass: document.documentElement.classList.contains('active'),
                    htmlDataUnit: document.documentElement.getAttribute('data-unit'),
                    activeUnitAttr: document.documentElement.dataset.activeUnit,
                    dataUnitTags: [...document.querySelectorAll('[data-unit]')].map((el) => el.tagName),
                })"""
            )
            self.assertIsNone(html_hygiene["ariaPressed"], "<html> must not receive aria-pressed")
            self.assertFalse(html_hygiene["hasActiveClass"], "<html> must not receive class='active'")
            self.assertIsNone(html_hygiene["htmlDataUnit"], "<html> must not collide with [data-unit] controls")
            self.assertEqual(html_hygiene["activeUnitAttr"], "ft")
            self.assertEqual(html_hygiene["dataUnitTags"], ["BUTTON", "BUTTON"])

            page.evaluate(
                """() => {
                    window.__origSetLayoutProperty = window.__map.setLayoutProperty.bind(window.__map);
                    window.__setLayoutCalls = [];
                    window.__map.setLayoutProperty = function(layer, prop, value, options) {
                        window.__setLayoutCalls.push({ layer, prop });
                        return window.__origSetLayoutProperty(layer, prop, value, options);
                    };
                }"""
            )
            page.click("h1")
            page.wait_for_timeout(150)
            h1_calls = page.evaluate("() => window.__setLayoutCalls.length")
            self.assertEqual(h1_calls, 0, "Clicking <h1> must trigger 0 setLayoutProperty calls")

            pmtiles_before = len([u for u in all_requests if ".pmtiles" in u])
            page.evaluate("() => { window.__setLayoutCalls = []; }")
            page.click("#unit-m")
            page.wait_for_timeout(300)
            m_state = page.evaluate(
                """() => ({
                    depthUnit: window.__depthUnit,
                    mapUnit: window.__mapUnit,
                    docUnit: document.documentElement.dataset.activeUnit,
                    htmlAriaPressed: document.documentElement.getAttribute('aria-pressed'),
                    htmlHasActive: document.documentElement.classList.contains('active'),
                    layoutCalls: window.__setLayoutCalls.length,
                    pressedM: document.querySelector('button[data-unit="m"]').getAttribute('aria-pressed'),
                    pressedFt: document.querySelector('button[data-unit="ft"]').getAttribute('aria-pressed'),
                    readout: document.querySelector('[data-testid="depth-unit-readout"]').textContent,
                    contourExpr: JSON.stringify(window.__map.getLayoutProperty('chart-noaa-depcnt-labels', 'text-field')),
                    soundingExpr: JSON.stringify(window.__map.getLayoutProperty('chart-noaa-soundings', 'text-field')),
                })"""
            )
            self.assertEqual(m_state["depthUnit"], "m")
            self.assertEqual(m_state["mapUnit"], "m")
            self.assertEqual(m_state["docUnit"], "m")
            self.assertIsNone(m_state["htmlAriaPressed"])
            self.assertFalse(m_state["htmlHasActive"])
            self.assertEqual(m_state["layoutCalls"], 3, "Clicking #unit-m must trigger exactly 3 setLayoutProperty calls")
            self.assertEqual(m_state["pressedM"], "true")
            self.assertEqual(m_state["pressedFt"], "false")
            self.assertIn("meters", m_state["readout"].lower())
            self.assertIn(" m", m_state["contourExpr"])
            self.assertNotIn("3.28084", m_state["soundingExpr"])

            page.evaluate("() => { window.__setLayoutCalls = []; }")
            page.click("#unit-ft")
            page.wait_for_timeout(300)
            ft_state = page.evaluate(
                """() => ({
                    depthUnit: window.__depthUnit,
                    docUnit: document.documentElement.dataset.activeUnit,
                    htmlAriaPressed: document.documentElement.getAttribute('aria-pressed'),
                    htmlHasActive: document.documentElement.classList.contains('active'),
                    layoutCalls: window.__setLayoutCalls.length,
                    pressedFt: document.querySelector('button[data-unit="ft"]').getAttribute('aria-pressed'),
                    readout: document.querySelector('[data-testid="depth-unit-readout"]').textContent,
                    contourExpr: JSON.stringify(window.__map.getLayoutProperty('chart-noaa-depcnt-labels', 'text-field')),
                    soundingExpr: JSON.stringify(window.__map.getLayoutProperty('chart-noaa-soundings', 'text-field')),
                })"""
            )
            page.evaluate(
                """() => {
                    if (window.__origSetLayoutProperty) {
                        window.__map.setLayoutProperty = window.__origSetLayoutProperty;
                    }
                }"""
            )
            self.assertEqual(ft_state["depthUnit"], "ft")
            self.assertEqual(ft_state["docUnit"], "ft")
            self.assertIsNone(ft_state["htmlAriaPressed"])
            self.assertFalse(ft_state["htmlHasActive"])
            self.assertEqual(ft_state["layoutCalls"], 3, "Clicking #unit-ft must trigger exactly 3 setLayoutProperty calls")
            self.assertEqual(ft_state["pressedFt"], "true")
            self.assertIn("feet", ft_state["readout"].lower())
            self.assertIn(" ft", ft_state["contourExpr"])
            self.assertIn("3.28084", ft_state["soundingExpr"])

            pmtiles_after = len([u for u in all_requests if ".pmtiles" in u])
            self.assertEqual(
                pmtiles_after - pmtiles_before,
                0,
                "Depth unit toggle must be strictly client-side with zero .pmtiles refetches",
            )
            self.assertEqual(
                [u for u in all_requests if re.search(r"(feet|_ft)\.pmtiles", u, re.IGNORECASE)],
                [],
                "Must never request pre-converted feet PMTiles archives",
            )

            # Pan outside New England bbox (lon=-45, lat=42, z=5): global basemap renders with bounded requests (<= 250).
            reqs_before_outside = len(all_requests)
            _jump_and_wait_idle(page, -45.0, 42.0, 5.0)
            page.wait_for_timeout(300)
            outside_stats = _sample_canvas_stats(page)
            self.assertIn("global-land", outside_stats["rendered_layers"])
            self.assertLessEqual(
                len(all_requests) - reqs_before_outside,
                250,
                "Outside-New-England pan must remain bounded without retry loops",
            )
            self.assertEqual(page_errors, [])
            self.assertEqual(console_errors, [])
        finally:
            ctx.close()

    def test_simulated_404_and_503_regional_tile_outage_degrades_gracefully(self) -> None:
        """Regional archive HTTP 404/503 displays degraded notice, preserves canvas, and emits 0 pageerrors."""
        for status_code in (404, 503):
            with self.subTest(status_code=status_code):
                ctx, page = self._new_page()
                try:
                    page_errors: list[str] = []
                    page.on("pageerror", lambda err: page_errors.append(str(err)))
                    def _fulfill_outage(route: Any) -> None:
                        route.fulfill(
                            status=status_code,
                            headers={"Access-Control-Allow-Origin": "*"},
                            body=f"Simulated HTTP {status_code}",
                        )

                    page.route("**/noaa-enc-new-england.pmtiles*", _fulfill_outage)
                    page.goto(f"{self._preview_base_url}/index.html", wait_until="networkidle", timeout=45000)
                    page.locator("[data-testid='tile-degraded-notice']").wait_for(state="visible", timeout=20000)
                    notice_text = page.locator("[data-testid='tile-degraded-notice']").inner_text()
                    self.assertIn(str(status_code), notice_text)
                    page.wait_for_function(
                        "() => window.__map && window.__map.queryRenderedFeatures({layers:['chart-land']}).length > 0",
                        timeout=20000,
                    )
                    self.assertEqual(page_errors, [], f"Uncaught pageerror under HTTP {status_code}: {page_errors}")
                    stats = _sample_canvas_stats(page)
                    self.assertGreaterEqual(stats["unique_colors"], 10)
                    self.assertIn("chart-land", stats["rendered_layers"])
                finally:
                    ctx.close()

    def test_blocked_and_unreachable_manifest_shows_error_and_retry_recovers(self) -> None:
        """Missing (404) or CORS/network-aborted manifest shows explicit error UI with working Retry."""
        # Case 1: HTTP 404 unreachable manifest
        ctx, page = self._new_page()
        try:
            page_errors: list[str] = []
            page.on("pageerror", lambda err: page_errors.append(str(err)))
            page.goto(
                f"{self._preview_base_url}/index.html?manifest={self._preview_base_url}/missing-manifest.json",
                wait_until="networkidle",
                timeout=30000,
            )
            err_panel = page.locator("[data-testid='manifest-error']")
            err_panel.wait_for(state="visible", timeout=10000)
            err_text = err_panel.inner_text().lower()
            self.assertIn("error", err_text)
            self.assertIn("unavailable", err_text)
            self.assertIn("retry", err_text)
            self.assertTrue(page.locator("[data-testid='not-for-navigation']").is_visible())
            self.assertEqual(page_errors, [])
        finally:
            ctx.close()

        # Case 2: Aborted / CORS-blocked manifest, followed by working Retry recovery
        ctx2, page2 = self._new_page()
        try:
            page2_errors: list[str] = []
            page2.on("pageerror", lambda err: page2_errors.append(str(err)))
            blocked = {"active": True}

            def _handle_manifest(route: Any) -> None:
                if blocked["active"]:
                    route.abort("failed")
                else:
                    route.continue_()

            page2.route("**/manifest.json", _handle_manifest)
            page2.goto(f"{self._preview_base_url}/index.html", wait_until="networkidle", timeout=30000)
            err_panel2 = page2.locator("[data-testid='manifest-error']")
            err_panel2.wait_for(state="visible", timeout=10000)
            self.assertIn("unavailable", err_panel2.inner_text().lower())
            self.assertEqual(page2_errors, [])

            # Unblock and click Retry -> preview recovers cleanly
            blocked["active"] = False
            page2.click("#manifest-retry-btn")
            page2.wait_for_function("() => window.__map && window.__map.loaded()", timeout=60000)
            self.assertFalse(err_panel2.is_visible())
            self.assertEqual(page2_errors, [])
        finally:
            ctx2.close()


if __name__ == "__main__":
    unittest.main()
