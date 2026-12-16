# V5.1 Tideline-Style Nautical Chart Release

> **Not for navigation.** All bathymetry, depth contours, shoals, seabed labels, and coastline overlays in this release are display-only reference layers compiled from public upstream sources. Official marine navigation requires current NOAA Electronic Navigational Charts (ENCs) on certified navigation systems.

## 1. Release Summary

Milestone V5.1 publishes four immutable PMTiles v3 vector archives through the Town of Provincetown Railway maps delivery service (`https://maps-delivery-production.up.railway.app`) alongside a signed-out, zero-build Tideline-style MapLibre GL JS preview (`maps/preview/index.html`).

- **Active Release Edition**: `2026-12-16.3` (`manifest_id: "ptown-maps"`, `schema_version: 1`, `status: "published"`)
- **Catalog Revision**: `1b33e125bfa58d83e74198788b93be5686fdcaf2`
- **Live Immutable Manifest URL**: `https://maps-delivery-production.up.railway.app/v1/maps/manifests/2026-12-16.3/manifest.json`
- **Immutable Manifest SHA-256**: `e5fb706757c2d6a6b82607b292ee2cb8a458c2e8c8ff27fd7dfbd4ee23db8e69` (`252,395` bytes; `Cache-Control: public, max-age=31536000, immutable`; ETag `"4601c11de082a60e7884dc94d24c34ff"`)
- **Live Current Pointer URL**: `https://maps-delivery-production.up.railway.app/v1/maps/manifests/current.json` (`Cache-Control: public, max-age=60`; ETag `"1a96dc033ee3622c848653f8adfe4024"` at V5.1 publication). Edition `2026-12-16.3` is the immutable V5.1 release edition, while `current.json` (and its ETag) advances monotonically as subsequent milestones publish additive layers while retaining all four V5.1 basemap assets.
- **Pinned Preview Manifest Copy**: `maps/preview/manifest.json` (byte-for-byte identical to the live `2026-12-16.3` manifest; validated with `0` errors by `python -B -m maps.validate`)
- **Total Hosted V5.1 Basemap Payload**: `389,043,427` bytes (`371.02 MiB`) across `4` immutable PMTiles v3 archives
- **Access Model**: Strictly public and signed-out (`credentials: "omit"`), CORS-enabled for `https://town-of-provincetown.github.io` and local development origins, with zero external application or harbor-management backend runtime calls.

### Published PMTiles v3 Archives

| Asset ID | Edition | Live HTTPS URL | Size (Bytes) | SHA-256 | Bounds (WGS84) | Zooms | Vector Layers | V1 Catalog Parent |
|---|---|---|---:|---|---|---|---|---|
| `basemap.global` | `2026-12-16.1` | `https://maps-delivery-production.up.railway.app/v1/maps/editions/basemap.global/2026-12-16.1/global-basemap.pmtiles` | `1,999,350` | `1675d35fe186b565e43bce49bac097188df883f57bb205707576b68297925f20` | `[-180.0, -85.0511, 180.0, 85.0511]` | `0`–`5` | `land`, `ocean`, `boundaries`, `places` | `boundaries.reference` (`2026-12-14.1`) |
| `basemap.protomaps-new-england` | `2026-12-16.1` | `https://maps-delivery-production.up.railway.app/v1/maps/editions/basemap.protomaps-new-england/2026-12-16.1/protomaps-new-england.pmtiles` | `315,022,648` | `fe4861d6ed7756e9a91af410606308b40d2a537783b6efb80a27129c9af4f5e4` | `[-74.0, 40.5, -66.5, 47.6]` | `0`–`14` | `earth`, `water`, `places`, `roads`, `boundaries` | `boundaries.municipal` (`2026-12-14.1`) |
| `basemap.nautical-shoals` | `2026-12-16.1` | `https://maps-delivery-production.up.railway.app/v1/maps/editions/basemap.nautical-shoals/2026-12-16.1/shoals-new-england.pmtiles` | `1,410,617` | `5b345c1bc9577f4bc1ebce13460af04b959b2f187e4e287ae388ebebe1a72abe` | `[-74.0, 40.5, -66.5, 47.6]` | `0`–`9` | `shoals` | `basemap.nautical` (`2026-12-14.1`) |
| `basemap.nautical-enc-detail` | `2026-12-16.1` | `https://maps-delivery-production.up.railway.app/v1/maps/editions/basemap.nautical-enc-detail/2026-12-16.1/noaa-enc-new-england.pmtiles` | `70,610,812` | `2d3b1598b80fe9037333179a0403a1dc74df02da004c3f6b7d64137c25b807ef` | `[-74.0, 40.5, -66.5, 47.6]` | `10`–`14` | `depare`, `drgare`, `depcnt`, `sndwav`, `soundg`, `sbdare` | `basemap.nautical` (`2026-12-14.1`) |

All four archives use deterministic PMTiles v3 encoding (`internal_compression = GZIP`, `tile_compression = GZIP`, `clustered = true`, root directory `<= 16,257` bytes, `mtime = 0`).

---

## 2. Provenance, Licensing, Attribution, and Governance

Every archive is built reproducibly from pinned public sources documented in `maps/builders/{global_basemap,protomaps_ne,noaa_enc}/sources.json` and contains zero restricted catalog records or private fields.

| Layer Family | Upstream Source & Pin | License | Required Visible Attribution | Safety / Display Notice |
|---|---|---|---|---|
| Global Vector Basemap (`#193`) | Natural Earth `v5.1.2` (`nvkelso/natural-earth-vector` commit `f1890d9f152c896d250a77557a5751a93d494776`, 2022-05-13) — 1:50m land, ocean, lakes, admin boundaries, countries, populated places + 1:10m marine labels | Public Domain | `Made with Natural Earth (Public Domain)` | `Not for navigation. Low-zoom reference basemap only.` |
| New England Protomaps (`#194`) | Protomaps `20261216.pmtiles` (`v4.15.2`, OSM replication `2026-12-16T04:00:00Z`, `b3sum: 12068adc9104c21591250a8a67d160bfc7eeeed40f7b32079a8b48fd069aec0a`) extracted via coalesced HTTP Range requests over `[-74.0, 40.5, -66.5, 47.6]` | `ODbL-1.0` (`https://opendatacommons.org/licenses/odbl/1-0/`) | `© OpenStreetMap contributors; Protomaps` | `Not for navigation. Derived from OpenStreetMap via Protomaps for regional coastal and municipal reference display.` |
| NOAA ENC Shoals & Detailed Nautical (`#195`) | NOAA Office of Coast Survey S-57 state archives (`ME`, `NH`, `MA`, `RI`, `CT`, `81.9 MB` total, `538` unique cells) + `ENCProdCat.xml` (`2026-12-16`) | Public Domain (`17 U.S.C. § 105`) | `NOAA Office of Coast Survey ENC (not for navigation)` | `Not for navigation. Display-only bathymetry and nautical chart layers derived from NOAA S-57 ENC cells (raw meters below MLLW).` |

### ENC Scale-Band Deduplication and Datum Audit

- **Scale priority**: Detailed ENC layers (`depare`, `drgare`, `depcnt`, `sndwav`, `soundg`, `sbdare`) are compiled in strict priority `US6 > US5 > US4` using `M_COVR` difference clipping (`510` compiled detail cells; `535` compiled shoal cells across `US6`–`US2`).
- **Zero duplicate coverage**: Automated QA (`maps/builders/noaa_enc/qa_report.json`) audited `54,095` `depare` features and `266,174` `soundg` features with `0` cross-band overlaps, `0` intra-band overlap pairs, and `0` duplicate soundings — explicitly confirming `US5MA1LQ` (Provincetown Harbor) preempts `US4MA1GF` (`0.005625 deg²` raw overlap reduced to `0.0`) and `US6ME56M` preempts `US5ME3GG` (`3.0864e-05 deg²` reduced to `0.0`).
- **Non-MLLW cell exclusion**: Cell `US5BOSDB` (`US5BOSDB.000`, Mystic River / inland Charles River Basin) declares `DSPM_SDAT = 24` (Local datum) instead of `DSPM_SDAT = 12` (MLLW) and is explicitly excluded from MLLW compilation (`537` of `538` unique cells included).
- **Restricted records excluded**: Restricted Center for Coastal Studies originals (`terrain.bathymetry-survey`, `terrain.bathymetry-edited`, `coast.eelgrass-survey`) and prohibited-redistribution imagery remain completely excluded from V5.1 hosted storage.

---

## 3. Vertical Datum and Client-Side Depth Units (`m` ↔ `ft`)

Both NOAA ENC archives declare the exact four-key vertical datum block required by the V5.1 manifest schema:

```json
{
  "datum": "MLLW",
  "epoch": "1983-2001",
  "units": "m",
  "positive": "down"
}
```

- **Raw metric storage**: Vector tile attributes (`VALSOU`, `VALDCO`, `DRVAL1`, `DRVAL2`) remain in raw NOAA S-57 meters below Mean Lower Low Water (`positive: "down"`). Negative values indicate drying heights above MLLW.
- **Client-side unit toggle**: `maps/preview/preview.mjs` defaults to feet (`ft`) and converts raw metric values on the fly using `M_TO_FT = 3.28084` inside MapLibre `text-field` expressions on `chart-noaa-soundings`, `chart-noaa-depcnt-labels`, and `chart-noaa-drgare-labels`.
- **Zero tile refetch on toggle**: Switching between `Feet (ft)` and `Meters (m)` updates DOM state (`aria-pressed`, `window.__depthUnit`, `window.__mapUnit`, `document.documentElement.dataset.activeUnit`, depth legend bands) and MapLibre expressions strictly client-side, producing **`0` additional `.pmtiles` network requests** and never requesting pre-converted `*feet.pmtiles` or `*_ft.pmtiles` archives.

### Spot-Checked Control Conversions (Provincetown Harbor — `US5MA1LQ`)

| Feature Layer & Location | Raw S-57 Attribute (MLLW) | Meters (`m`) Display | Feet (`ft`) Display (`× 3.28084`) | Notes |
|---|---:|---|---|---|
| `depare` intertidal flat (`-70.188874, 42.047314`) | `DRVAL1 = -2.8`, `DRVAL2 = 0.0` | `0–2 m` shoal band (`#D2E4EB`) | `0–7 ft` shoal band (`#D2E4EB`) | Drying intertidal flat west of MacMillan Pier |
| `depcnt` shallow contour (`-70.186364, 42.039519`) | `VALDCO = 2.0` | `2 m` | `7 ft` | Inner Provincetown Harbor contour |
| `depcnt` mid-harbor contour (`-70.148036, 42.033392`) | `VALDCO = 20.0` | `20 m` | `66 ft` | Cape Cod Bay approach contour |
| `depcnt` deep contour (`-70.179633, 42.019441`) | `VALDCO = 30.0` | `30 m` | `98 ft` | Outer harbor approach |
| `soundg` approach sounding (`-70.197493, 42.019519`) | `VALSOU = 37.9` | `37.9` | `124` | Verified in `US5MA1LQ` `qa_report.json` |
| `soundg` nearshore sounding (`-70.1843, 42.0510`, tile `14/4997/6078`) | `VALSOU = 0.8` | `0.8` | `3` | Shallow approach near MacMillan Pier |
| `drgare` maintained channel (`US5MA1HK`, `-70.612159, 41.7426`) | `DRVAL1 = 9.9` (`Buzzards Bay Channel RIQ`) | `Buzzards Bay Channel RIQ · 9.9 m` | `Buzzards Bay Channel RIQ · 32 ft` | Verified maintained dredged channel label |
| `sbdare` seabed nature (`-70.177479, 42.045057` / `-70.174744, 42.037645`) | `NATSUR = "4"` / `NATSUR = "1"` | `S` (Sand) / `M` (Mud) | `S` (Sand) / `M` (Mud) | Unit-independent hydrographic bottom code |

---

## 4. Live HTTPS `206 Partial Content` Telemetry and Operating Cost

Measured live against `https://maps-delivery-production.up.railway.app` (`edition: 2026-12-16.3`) with `Origin: https://town-of-provincetown.github.io` across a complete Atlantic-to-Harbor pan (`10` multi-zoom tiles from `z4` through `z14`):

| Archive (`asset_id`) | Archive Size | Sampled Tiles (`z/x/y`) | HTTP `206` Requests | Wire Bytes Transferred | Bandwidth Saved | CORS `ACAO` |
|---|---:|---|---:|---:|---:|---|
| `basemap.global` | `1,999,350` B (`1.91 MiB`) | North Atlantic `4/5/5`, New England `5/9/11` | `3` | `27,529` B (`26.88 KiB`) | `98.62%` | `https://town-of-provincetown.github.io` |
| `basemap.protomaps-new-england` | `315,022,648` B (`300.43 MiB`) | Cape Cod Bay `8/77/95`, Provincetown Harbor `12/1249/1519`, MacMillan Pier `14/4997/6079` | `6` | `81,481` B (`79.57 KiB`) | `99.97%` | `https://town-of-provincetown.github.io` |
| `basemap.nautical-shoals` | `1,410,617` B (`1.35 MiB`) | Cape Cod Bay `8/77/95`, Provincetown Approach `9/156/189` | `3` | `72,211` B (`70.52 KiB`) | `94.88%` | `https://town-of-provincetown.github.io` |
| `basemap.nautical-enc-detail` | `70,610,812` B (`67.34 MiB`) | Cape Cod Bay `10/311/380`, Provincetown Harbor `12/1249/1519`, MacMillan Pier `14/4997/6079` | `5` | `68,080` B (`66.48 KiB`) | `99.90%` | `https://town-of-provincetown.github.io` |
| **Combined 4-Archive Pan** | **`389,043,427` B (`371.02 MiB`)** | **10 multi-zoom tiles (`z4`–`z14`)** | **`17` (`206×17`)** | **`249,301` B (`243.46 KiB`)** | **`99.94%`** | `https://town-of-provincetown.github.io` |

- **Projected steady-state monthly Railway cost** (`10,000` sessions/month at `2.5 MB/session` Range traffic, measured by `maps.pipeline.verify_published` and read-only `maps-monitor`): **`$4.84/mo`** (`$4.842809/mo`) versus **`$198.11/mo`** without HTTP Byte-Range delivery (**`99.36%` egress cost reduction**), remaining well within the `$15/mo` warning threshold.

---

## 5. Zoom Transitions, Alignment Verification, and Render Evidence

The signed-out Tideline preview (`maps/preview/index.html`) was verified end-to-end in headless Chromium WebGL2 (`1280×800`, `canvasContextAttributes.preserveDrawingBuffer: true`) against live `https://maps-delivery-production.up.railway.app`:

| Viewpoint & Zoom | Center (`lon, lat`) | Active Basemap & Nautical Layers Verified | Canvas Distinct Colors (64×64 Sample) | Transition & Alignment Result |
|---|---|---|---|---|
| North Atlantic (`z4`) | `-45.0, 42.0` | `global-ocean`, `global-land`, `global-coastline`, `global-lakes`, `global-boundaries`, `global-marine-labels`, `global-place-labels`, `chart-graticule-*` | `183` | Smooth North Atlantic overview; `0` regional retries outside NE bounds |
| Cape Cod Bay (`z8`) | `-70.30, 41.90` | `chart-ne-ocean-mask`, `chart-shoals` (`maxzoom: 10`), `chart-land`, `chart-shoreline`, `chart-water-inland`, `chart-boundaries`, `chart-place-labels`, `chart-graticule-*` | `307` | Clean shoals rendering; `0` detailed ENC features below `z10` |
| Provincetown Handoff (`z10`) | `-70.1846, 42.0509` | `chart-noaa-depare` (`minzoom: 10`), `chart-noaa-drgare-fill`, `chart-land`, `chart-shoreline`, `chart-roads`, `chart-water-labels`, `chart-place-labels` | `130` | Exact `z9 → z10` zero-gap, zero-overlap handoff (`chart-shoals` absent at `z10`) |
| Provincetown Harbor (`z12`) | `-70.1846, 42.0509` | `chart-noaa-depare` (4-step `DRVAL2`), `chart-noaa-depcnt-line`, `chart-noaa-depcnt-labels`, `chart-noaa-soundings`, `chart-land` above bathymetry, `chart-roads` | `473` | Coastline cleanly clips coarse ENC edges; contours and soundings align with harbor basin |
| MacMillan Pier (`z14`) | `-70.1843, 42.0510` | `chart-noaa-depare`, `chart-noaa-depcnt-*`, `chart-noaa-soundings`, `chart-noaa-seabed` (`S`/`M`/`R`), `chart-land`, `chart-shoreline`, `chart-roads`, `chart-water-labels` | `245` | Harbor waterfront, shallow intertidal shoals, and seabed nature align with MacMillan Pier |
| Overzoom (`z16.5`) | `-70.1843, 42.0510` | All `z14` `protomaps` and `noaa` layers overzoomed without upper layer `maxzoom` cutoff | `164` | Coastline and depth layers remain rendered; `0` blank frames or uncaught errors |

- **Outside-New-England pan check (`lon = -45.0, lat = 42.0, z = 5`)**: Explicit regional source `bounds: [-74.0, 40.5, -66.5, 47.6]` prevent MapLibre from issuing regional requests outside New England (`11` incremental requests on pan, well below the `<= 250` request cap, `0` retry loops).
- **Signed-out & independence verification**: Zero cookies or authorization credentials sent, `0` `pageerror`s, `0` console errors, `18` HTTP `206` Range responses on initial harbor load, and `0` external harbor-application requests.
- **Reproducible alignment screenshots**: To honor the UTF-8 non-binary Git repository invariant (`<= 5 MiB`, no binary images in catalog commits), alignment screenshots are generated ephemerally during automated Playwright verification (`tests/maps/test_basemaps_release.py`) and can be captured locally on demand against `maps/preview/index.html` using the preset buttons (`North Atlantic`, `Cape Cod Bay`, `Provincetown Harbor`, `MacMillan Pier`).

---

## 6. Missing-Tile, Blocked-Manifest, and Negative HTTP Behavior

### Live Delivery Service Negative Probes (`https://maps-delivery-production.up.railway.app`)

| Probe | Request | HTTP Status | `Content-Range` | `Access-Control-Allow-Origin` |
|---|---|---:|---|---|
| Missing asset | `GET /v1/maps/editions/basemap.global/2026-12-16.1/does-not-exist.pmtiles` | `404` | *(none)* | `https://town-of-provincetown.github.io` |
| Missing edition manifest | `GET /v1/maps/manifests/2026-01-01.1/manifest.json` | `404` | *(none)* | `https://town-of-provincetown.github.io` |
| Candidate `builds/` path | `GET /v1/maps/builds/m3-196-2026-12-16.3/manifests/2026-12-16.3/manifest.json` | `404` | *(none)* | `https://town-of-provincetown.github.io` |
| Candidate bucket prefix | `GET /v1/maps/candidates/builds/b1/test.pmtiles` | `403` | *(none)* | *(omitted)* |
| Restricted bucket prefix | `GET /v1/maps/restricted/originals/ccs/2026-12-15.1/bathy.tif` | `403` | *(none)* | *(omitted)* |
| Unsatisfiable byte range | `GET .../global-basemap.pmtiles` (`Range: bytes=999999999-9999999999`) | `416` | `bytes */1999350` | `https://town-of-provincetown.github.io` |
| Multi-range header | `GET .../global-basemap.pmtiles` (`Range: bytes=0-10, 20-30`) | `416` | `bytes */1999350` | `https://town-of-provincetown.github.io` |

### Preview Client Degradation Handling (`maps/preview/`)

1. **Missing or failing regional tile archive (`HTTP 404` / `503`)**: MapLibre emits a source `error` event caught cleanly by `preview.mjs` (`0` uncaught `pageerror`s). The non-blocking status banner (`[data-testid="tile-degraded-notice"]`, `role="status"`) notifies the viewer which source is degraded while the canvas remains interactive and continues rendering all healthy layers (for example, `basemap.protomaps-new-england` and `basemap.global` stay rendered if `noaa` returns `503`).
2. **Unreachable, `404`, or CORS-blocked manifest**: `resolveBasemapManifest()` fails cleanly with `0` uncaught `pageerror`s and reveals the explicit error alert panel (`[data-testid="manifest-error"]`, `role="alert"`) displaying `"Chart manifest unavailable"`, the exact error detail, and a working `"Retry"` button while preserving the always-visible `"Not for navigation"` notice and attribution footer.

---

## 7. Live Publication and V5.1 Rollback Drill Evidence

V5.1 publication and rollback were executed live against Railway Object Storage (`map-candidates` and `map-published`) and verified through `https://maps-delivery-production.up.railway.app` using the `#192` publication pipeline (`maps.pipeline`) with zero service restarts (`maps-delivery` deployment `1e00f704-b6da-4918-9032-f4f63c8c5e98` remained `SUCCESS` continuously):

1. **V5.1 Staging & 7-Gate Atomic Promotion (`2026-12-16.1 → 2026-12-16.3`)**:
   - Candidate staging (`build_id: "m3-196-2026-12-16.3"`): `389,295,822` bytes (`4` PMTiles archives + `manifests/2026-12-16.3/manifest.json`) staged to `map-candidates` in `18.38s`.
   - Atomic promotion (`publish_candidate_s3`): passed `7/7` pre-publish gates (strict JSON depth, external-URL gate, `#191` schema/rights/bounds/datum validation, streaming SHA-256 + size checks, bounded PMTiles v3 header/directory checks, immutability guard, monotonic edition guard + strong ETag `If-Match` CAS swap) in `89.19s`.
   - `manifests/current.json` CAS transition: `"17113fa8f61fb94521077b7f01a25aa9"` (`2026-12-16.1`) → `"d44f664915855c039faff71467c7e680"` (`2026-12-16.3`).
   - Audit record persisted at `manifests/history/2026-12-16.3.json` (`passed: true`, `asset_count: 4`, `total_size_bytes: 389043427`).
2. **Forward Monotonic Drill Promotion (`2026-12-16.3 → 2026-12-16.4`)**:
   - Staged verified follow-on drill manifest `2026-12-16.4` (`manifest_sha256: 76f4f856ebf5c98d2f04e8a83bc02bacf34f618460486c8686ec802f55532772`) reusing the `4` immutable basemap assets (`reused_keys: 4`) and promoted via CAS in `40.42s` (`"d44f664915855c039faff71467c7e680"` → `"7c0922e091467ab30070addbd42a6690"`).
   - Verified live over HTTPS: `GET /v1/maps/manifests/current.json` returned `HTTP 200` with `edition: "2026-12-16.4"`.
3. **Condition #3 Mismatch Refusal**:
   - Calling `rollback_published_s3(target_edition="2026-12-16.3", expected_current="2026-12-16.1")` while live was `2026-12-16.4` was cleanly rejected (`PipelineRejectionError: rollback_current_mismatch`), leaving the live pointer unchanged.
4. **3-Condition Atomic Rollback (`2026-12-16.4 → 2026-12-16.3`)**:
   - Executed `rollback_published_s3` enforcing all three Town CI/CD automatic recovery conditions:
     - **Condition 1**: Verified `manifests/history/2026-12-16.3.json` (`passed: true`, exact manifest SHA-256 match).
     - **Condition 2**: Re-validated `manifests/2026-12-16.3/manifest.json` against the catalog root and stream-verified all `4` immutable archives (`389,043,427` bytes) for exact size, SHA-256, and PMTiles v3 directory integrity.
     - **Condition 3**: Atomically swapped `manifests/current.json` with strong ETag `If-Match: "7c0922e091467ab30070addbd42a6690"` → `"1a96dc033ee3622c848653f8adfe4024"` in **`47.00s`**.
   - Confirmed live over HTTPS (`GET /v1/maps/manifests/current.json` → `HTTP 200`, `edition: "2026-12-16.3"`, `rolled_back_from: "2026-12-16.4"`).
5. **Post-Rollback Verification and Hygiene**:
   - `verify_published`: `ok: true`, `failure_count: 0`, `asset_count: 4`, `verify_duration_s: 6.73s`.
   - Read-only `run_pipeline_monitor` (`maps-monitor`): `ok: true`, `severity: "ok"`, `alert_count: 0`.
   - Live HTTP smoke suite (`deploy.railway.maps.smoke_test.run_http_smoke`): **`8/8` checks PASS** on both `basemap.protomaps-new-england` (`31,450` B wire / `99.99%` saved) and `basemap.nautical-enc-detail` (`28,126` B wire / `99.96%` saved).
   - Temporary candidate build objects removed from `map-candidates` (`0` objects / `0` bytes remaining).

---

## 8. Known Limitations

- **Display reference only (Not for navigation)**: Compiled NOAA ENC tiles omit real-time Local Notice to Mariners corrections, dynamic aids to navigation updates, and official S-52 ECDIS symbology.
- **Basemap layer scope**: `basemap.protomaps-new-england` retains the five core basemap layers (`earth`, `water`, `places`, `roads`, `boundaries`) to balance regional tile size and egress cost; detailed Provincetown buildings, parcels, topobathymetry, aerial imagery, and aids to navigation are published in subsequent V5.2 layers.
- **Non-MLLW inland cell exclusion**: NOAA cell `US5BOSDB` (Mystic River / Charles River Basin, `DSPM_SDAT = 24`) is excluded so all published depth values conform consistently to `MLLW` (`1983-2001`).
- **Web Mercator latitude clamp**: `basemap.global` spans `[-180.0, -85.0511, 180.0, 85.0511]` degrees.
- **Font glyphs CDN dependency in standalone preview**: `maps/preview/preview.mjs` fetches open-licensed `Noto Sans Regular` PBF glyphs from `https://protomaps.github.io/basemaps-assets/fonts/{fontstack}/{range}.pbf`; offline air-gapped environments will still render geometry fills and lines cleanly even if glyph tiles are unreachable.
- **Static build snapshot**: V5.1 basemap archives represent the `2026-12-16` upstream snapshots (`Natural Earth v5.1.2`, `Protomaps 20261216.pmtiles`, `NOAA ENC 2026-12-16`) and are updated via new immutable monotonic editions through the `#192` pipeline.
