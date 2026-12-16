"""Playwright WebGL2 browser integration tests for standalone browser/maps/index.html (#202-#204, #200).

Runs all tests with zero skips when `playwright.sync_api` is installed in the Python
environment, and skips cleanly only when Playwright is absent (e.g. minimal non-browser CI).
"""

from __future__ import annotations

import functools
import http.server
import re
import threading
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
BROWSER_ROOT = REPO_ROOT / "browser"

WEBGL2_ARGS = [
    "--use-gl=angle",
    "--use-angle=swiftshader",
    "--enable-unsafe-swiftshader",
    "--ignore-gpu-blocklist",
]


class _QuietHandler(http.server.SimpleHTTPRequestHandler):
    def log_message(self, format: str, *args: object) -> None:  # noqa: A002
        return


class _StaticServer:
    def __init__(self, directory: Path) -> None:
        self._dir = directory
        self._server: http.server.ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None

    def __enter__(self) -> "_StaticServer":
        handler = functools.partial(_QuietHandler, directory=str(self._dir))
        self._server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()
        return self

    def __exit__(self, *exc: object) -> None:
        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()

    def url(self, rel: str) -> str:
        assert self._server is not None
        port = self._server.server_port
        return f"http://127.0.0.1:{port}/{rel.lstrip('/')}"


class StandaloneMapsBrowserTests(unittest.TestCase):
    """End-to-end headless Chromium WebGL2 checks for browser/maps/index.html."""

    _pw = None
    _browser = None

    @classmethod
    def setUpClass(cls) -> None:
        try:
            from playwright.sync_api import sync_playwright
        except ImportError as exc:
            raise unittest.SkipTest(f"playwright.sync_api unavailable: {exc}") from exc

        cls._pw = sync_playwright().start()
        cls._browser = cls._pw.chromium.launch(headless=True, args=WEBGL2_ARGS)

    @classmethod
    def tearDownClass(cls) -> None:
        if cls._browser is not None:
            cls._browser.close()
        if cls._pw is not None:
            cls._pw.stop()

    def _new_context(self, **kwargs):
        assert self._browser is not None
        return self._browser.new_context(storage_state=None, service_workers="block", **kwargs)

    def test_four_styles_camera_overlay_time_preservation_and_rapid_switching(self) -> None:
        with _StaticServer(REPO_ROOT) as srv:
            ctx = self._new_context(viewport={"width": 1370, "height": 940})
            try:
                page = ctx.new_page()
                pageerrors: list[str] = []
                console_errors: list[str] = []
                page.on("pageerror", lambda e: pageerrors.append(str(e)))
                page.on("console", lambda m: console_errors.append(m.text) if m.type == "error" else None)

                page.goto(srv.url("browser/maps/index.html"), wait_until="networkidle")
                page.wait_for_selector("canvas", state="visible")

                before = page.evaluate(
                    """() => {
                        window.__mapsApp.setCamera({ center: [-70.1843, 42.0510], zoom: 12.5, bearing: 15, pitch: 10 });
                        return window.__mapsApp.getState();
                    }"""
                )
                for sid in ("nautical", "satellite", "terrain", "forecast"):
                    page.locator(f'[data-style="{sid}"]').click()
                    page.wait_for_timeout(200)
                    if sid == "nautical":
                        txt = page.locator("body").inner_text().lower()
                        self.assertIn("not for navigation", txt)

                after = page.evaluate("() => window.__mapsApp.getState()")
                self.assertAlmostEqual(before["camera"]["center"][0], after["camera"]["center"][0], delta=0.001)
                self.assertAlmostEqual(before["camera"]["center"][1], after["camera"]["center"][1], delta=0.001)
                self.assertAlmostEqual(before["camera"]["zoom"], after["camera"]["zoom"], delta=0.05)
                self.assertAlmostEqual(before["camera"]["bearing"], after["camera"]["bearing"], delta=0.5)
                self.assertAlmostEqual(before["camera"]["pitch"], after["camera"]["pitch"], delta=0.5)
                self.assertEqual(before["overlays"], after["overlays"])
                self.assertEqual(before["time"], after["time"])

                # Rapid 40ms clicking must produce zero MapLibre race errors AND converge to final clicked style.
                for sid in ("nautical", "satellite", "terrain", "forecast", "nautical", "terrain", "satellite"):
                    page.locator(f'[data-style="{sid}"]').click()
                    page.wait_for_timeout(40)
                page.wait_for_function(
                    """() => {
                        const s = window.__mapsApp.getState();
                        const m = window.__mapsApp.map;
                        const ms = m && typeof m.getStyle === 'function' ? m.getStyle() : null;
                        return Boolean(s.style === 'satellite' && ms && ms.metadata && ms.metadata.styleId === 'satellite');
                    }""",
                    timeout=15000,
                )

                # LayerManager custom overlay, user layer toggles, and M6 extension hooks survive style switches
                # under live PMTiles load (verifying BLOCKER-2).
                page.evaluate(
                    """() => {
                        window.__extHooks = [];
                        window.__mapsApp.layerManager.mount({
                            id: 'test-custom-overlay',
                            sourceId: 'test-custom-src',
                            source: { type: 'geojson', data: { type: 'FeatureCollection', features: [] } },
                            layer: { id: 'test-custom-overlay', type: 'fill', source: 'test-custom-src' },
                        });
                        window.__mapsApp.registerOverlayExtension('test-ext', {
                            onStyleLoad(m, info) {
                                window.__extHooks.push({
                                    styleId: info.styleId,
                                    hasAnchor: Boolean(m.getLayer(info.anchorId)),
                                });
                            },
                        });
                    }"""
                )
                page.locator('input[data-layer="buildings"]').uncheck()
                page.locator('input[data-layer="eelgrass"]').check()
                page.locator('[data-style="nautical"]').click()
                page.wait_for_function(
                    """() => {
                        const m = window.__mapsApp.map;
                        const st = m && typeof m.getStyle === 'function' ? m.getStyle() : null;
                        return Boolean(
                            st && st.metadata && st.metadata.styleId === 'nautical' && m.getLayer('test-custom-overlay')
                        );
                    }""",
                    timeout=15000,
                )
                overlay_check = page.evaluate(
                    """() => {
                        const m = window.__mapsApp.map;
                        return {
                            hasCustom: Boolean(m.getLayer('test-custom-overlay')),
                            bldgVis: m.getLayoutProperty('nautical-local-buildings', 'visibility'),
                            eelVis: m.getLayoutProperty('nautical-eelgrass', 'visibility'),
                            extHooks: window.__extHooks,
                        };
                    }"""
                )
                self.assertTrue(overlay_check["hasCustom"])
                self.assertEqual(overlay_check["bldgVis"], "none")
                self.assertEqual(overlay_check["eelVis"], "visible")
                self.assertTrue(any(h["styleId"] == "nautical" and h["hasAnchor"] for h in overlay_check["extHooks"]))

                self.assertEqual(pageerrors, [])
                race_errs = [
                    e for e in console_errors if "style is not done loading" in e.lower() or "already exists" in e.lower()
                ]
                self.assertEqual(race_errs, [])
            finally:
                ctx.close()

    def test_satellite_503_and_offline_vector_fallback_and_terrain_503(self) -> None:
        with _StaticServer(BROWSER_ROOT) as srv:
            # 1. Upstream imagery 503 outage
            ctx = self._new_context(viewport={"width": 1370, "height": 940})
            try:
                pageerrors: list[str] = []
                imagery_503_hits = 0

                def _handle_503(route):
                    nonlocal imagery_503_hits
                    imagery_503_hits += 1
                    route.fulfill(status=503, body="Unavailable")

                ctx.route(re.compile(r"(tiles\.arcgis\.com|tiles\.maps\.eox\.at|gibs\.earthdata\.nasa\.gov)"), _handle_503)
                page = ctx.new_page()
                page.on("pageerror", lambda e: pageerrors.append(str(e)))
                page.goto(srv.url("maps/index.html?style=satellite"), wait_until="domcontentloaded")
                page.wait_for_timeout(1400)
                box = page.locator("canvas").first.bounding_box()
                self.assertIsNotNone(box)
                assert box is not None
                self.assertGreater(box["width"], 200)
                self.assertGreater(box["height"], 200)
                body_lower = page.locator("body").inner_text().lower()
                self.assertIn("imagery", body_lower)
                self.assertIn("unavailable", body_lower)
                self.assertGreater(imagery_503_hits, 0)
                self.assertEqual(pageerrors, [])
            finally:
                ctx.close()

            # 2. Offline mode degrades cleanly with visible canvas & zero pageerrors
            ctx_off = self._new_context(viewport={"width": 1370, "height": 940})
            try:
                pageerrors_off: list[str] = []
                ctx_off.route(re.compile(r"^https://"), lambda r: r.abort("internetdisconnected"))
                page = ctx_off.new_page()
                page.on("pageerror", lambda e: pageerrors_off.append(str(e)))
                page.goto(srv.url("maps/index.html?style=satellite"), wait_until="domcontentloaded")
                page.wait_for_timeout(800)
                ctx_off.set_offline(True)
                page.locator('[data-style="satellite"]').click()
                page.wait_for_timeout(600)
                box = page.locator("canvas").first.bounding_box()
                self.assertIsNotNone(box)
                assert box is not None
                self.assertGreater(box["width"], 200)
                self.assertEqual(pageerrors_off, [])
            finally:
                ctx_off.close()

            # 3. Terrain relief 503 keeps vector canvas intact
            ctx_ter = self._new_context(viewport={"width": 1370, "height": 940})
            try:
                pageerrors_ter: list[str] = []
                ctx_ter.route(re.compile(r"(relief|terrarium|shaded)"), lambda r: r.fulfill(status=503, body="Unavailable"))
                page = ctx_ter.new_page()
                page.on("pageerror", lambda e: pageerrors_ter.append(str(e)))
                page.goto(srv.url("maps/index.html?style=terrain"), wait_until="domcontentloaded")
                page.wait_for_timeout(1200)
                box = page.locator("canvas").first.bounding_box()
                self.assertIsNotNone(box)
                assert box is not None
                self.assertGreater(box["width"], 200)
                self.assertEqual(pageerrors_ter, [])
            finally:
                ctx_ter.close()

    def test_manifest_error_webgl_loss_xss_url_aria_mobile_and_reduced_motion(self) -> None:
        with _StaticServer(BROWSER_ROOT) as srv:
            # 1. Manifest HTTP 500 + malformed JSON -> clean visible error, and Retry updates catalogApp.resolver
            for status, body in ((500, "Internal Server Error"), (200, "{corrupt_json")):
                ctx = self._new_context(viewport={"width": 1370, "height": 940})
                try:
                    pageerrors: list[str] = []
                    fail_mode = {"active": True}
                    manifest_doc = (BROWSER_ROOT / "maps" / "manifest.json").read_text(encoding="utf-8")
                    retried_manifest = manifest_doc.replace('"2026-12-16.5"', '"2026-12-16.99-retried"')

                    def _make_handler(st: int, bd: str, flag: dict[str, bool], ok_body: str):
                        def _handle(route):
                            if flag["active"]:
                                route.fulfill(status=st, content_type="application/json", body=bd)
                            else:
                                route.fulfill(status=200, content_type="application/json", body=ok_body)

                        return _handle

                    ctx.route(
                        re.compile(r"(manifest[^/]*\.json|current\.json)"),
                        _make_handler(status, body, fail_mode, retried_manifest),
                    )
                    page = ctx.new_page()
                    page.on("pageerror", lambda e: pageerrors.append(str(e)))
                    page.goto(srv.url("maps/index.html"), wait_until="domcontentloaded")
                    page.wait_for_timeout(1000)
                    txt = page.locator("body").inner_text().lower()
                    self.assertTrue("error" in txt or "unavailable" in txt)
                    self.assertIn("retry", txt)
                    self.assertTrue(page.evaluate("() => window.__mapsApp.resolver === null"))

                    fail_mode["active"] = False
                    page.locator("#retry-manifest-btn").click()
                    page.wait_for_function(
                        "() => window.__mapsApp.resolver !== null && document.getElementById('error-panel').hidden === true",
                        timeout=8000,
                    )
                    self.assertEqual(
                        page.evaluate("() => window.__mapsApp.resolver.edition"),
                        "2026-12-16.99-retried",
                    )
                    self.assertEqual(pageerrors, [])
                finally:
                    ctx.close()

            # 2. WebGL context loss, XSS/malformed URL, ARIA, keyboard, reduced-motion hook
            ctx = self._new_context(viewport={"width": 1370, "height": 940}, reduced_motion="reduce")
            try:
                pageerrors = []
                page = ctx.new_page()
                page.on("pageerror", lambda e: pageerrors.append(str(e)))
                qs = (
                    "?lat=999&lon=abc&z=-5&style=%3Cimg%20src=x%20onerror=window.__xss=1%3E"
                    "&layers=__proto__,constructor,buildings&feature=%3Cscript%3Ewindow.__xss=2%3C/script%3E"
                )
                page.goto(srv.url("maps/index.html") + qs, wait_until="networkidle")
                page.wait_for_selector("canvas", state="visible")

                checks = page.evaluate(
                    """() => {
                        const canvas = document.querySelector('canvas');
                        const lost = new Event('webglcontextlost', { cancelable: true });
                        canvas.dispatchEvent(lost);
                        canvas.dispatchEvent(new Event('webglcontextrestored'));
                        const windMode = window.__mapsApp.getWindRenderMode();
                        const domWindMode = document.querySelector('[data-wind-mode]').getAttribute('data-wind-mode');
                        return {
                            xss: window.__xss || 0,
                            polluted: ({}).polluted !== undefined,
                            lostPrevented: lost.defaultPrevented,
                            windMode,
                            domWindMode,
                            overflow: document.documentElement.scrollWidth <= window.innerWidth,
                        };
                    }"""
                )
                self.assertEqual(checks["xss"], 0)
                self.assertFalse(checks["polluted"])
                self.assertTrue(checks["lostPrevented"])
                self.assertEqual(checks["domWindMode"], "static")
                self.assertEqual(checks["windMode"]["mode"], "static_barbs")
                self.assertFalse(checks["windMode"]["animating"])
                self.assertTrue(checks["windMode"]["paused"])
                self.assertTrue(checks["windMode"]["static"])
                self.assertTrue(checks["overflow"])

                page.keyboard.press("Tab")
                page.keyboard.press("Escape")
                self.assertEqual(pageerrors, [])
            finally:
                ctx.close()

            # 3. Mobile 390x844 touch viewport zero horizontal overflow AND zero vertical overlap across all 4 styles
            ctx_mob = self._new_context(
                viewport={"width": 390, "height": 844},
                is_mobile=True,
                has_touch=True,
            )
            try:
                pageerrors_mob: list[str] = []
                page = ctx_mob.new_page()
                page.on("pageerror", lambda e: pageerrors_mob.append(str(e)))
                page.goto(srv.url("maps/index.html"), wait_until="networkidle")
                page.wait_for_selector("canvas", state="visible")
                for sid in ("forecast", "nautical", "satellite", "terrain"):
                    page.locator(f'[data-style="{sid}"]').click()
                    page.wait_for_timeout(350)
                    geom = page.evaluate(
                        """() => {
                            const host = document.querySelector('.map-canvas-host').getBoundingClientRect();
                            const attr = document.getElementById('attribution-bar').getBoundingClientRect();
                            const sidebar = document.querySelector('.sidebar').getBoundingClientRect();
                            const firstPreset = document.querySelector('[data-preset="north-atlantic"]');
                            const btnRect = firstPreset.getBoundingClientRect();
                            const topHit = document.elementFromPoint(
                                btnRect.left + btnRect.width / 2,
                                btnRect.top + btnRect.height / 2,
                            );
                            return {
                                horizOk: document.documentElement.scrollWidth <= window.innerWidth,
                                hostBottom: host.bottom,
                                attrTop: attr.top,
                                attrBottom: attr.bottom,
                                sidebarTop: sidebar.top,
                                hitIsPresetBtn: topHit === firstPreset || firstPreset.contains(topHit),
                            };
                        }"""
                    )
                    self.assertTrue(geom["horizOk"], f"{sid}: horizontal overflow on mobile 390x844")
                    self.assertLessEqual(
                        geom["hostBottom"],
                        geom["attrTop"] + 1.0,
                        f"{sid}: map-canvas-host overlaps attribution bar ({geom})",
                    )
                    self.assertLessEqual(
                        geom["attrBottom"],
                        geom["sidebarTop"] + 1.0,
                        f"{sid}: attribution bar overlaps sidebar ({geom})",
                    )
                    self.assertTrue(geom["hitIsPresetBtn"], f"{sid}: first preset button occluded ({geom})")
                self.assertEqual(pageerrors_mob, [])
            finally:
                ctx_mob.close()


if __name__ == "__main__":
    unittest.main()

