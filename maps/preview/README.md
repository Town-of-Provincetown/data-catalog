# V5.1 Tideline-Style Nautical Chart Preview (`maps/preview/`)

Signed-out, zero-build MapLibre GL JS preview for the Town of Provincetown Data Catalog V5.1 nautical chart release (`edition: 2026-12-16.3`).

## What This Preview Demonstrates

- **Signed-out public access**: Uses `credentials: "omit"` for manifest and asset requests and makes zero third-party application or Harbor management backend calls.
- **Four hosted PMTiles v3 archives via HTTP `206 Partial Content`**:
  - `basemap.global` (`z0`–`z5`, Natural Earth v5.1.2 Public Domain)
  - `basemap.protomaps-new-england` (`z0`–`z14`, Protomaps / OpenStreetMap ODbL-1.0, `[-74.0, 40.5, -66.5, 47.6]`)
  - `basemap.nautical-shoals` (`z0`–`z9`, NOAA ENC shoals `DRVAL2 <= 5.5 m`, MLLW)
  - `basemap.nautical-enc-detail` (`z10`–`z14` with uncapped overzoom, NOAA ENC `depare`, `drgare`, `depcnt`, `sndwav`, `soundg`, `sbdare`, raw meters MLLW)
- **Client-side depth unit switching (`ft` ↔ `m`)**: Converts NOAA `VALSOU`, `VALDCO`, and `DRVAL1` raw-meter attributes strictly inside MapLibre expressions (`1 m = 3.28084 ft`) with zero additional tile fetches.
- **Always-visible safety & attribution UI**: Displays **"Not for navigation"** alongside Natural Earth, OpenStreetMap/Protomaps (ODbL-1.0), and NOAA Office of Coast Survey ENC attribution, plus explicit degraded-tile (`404`/`503`) and unavailable-manifest error states.

## Running Locally

Serve the repository root (or `maps/preview/`) over HTTP:

```bash
python3 -m http.server 8000 --directory maps/preview
```

Then open:

- Default Provincetown Harbor view (`z12`, bundled `2026-12-16.3` manifest):
  `http://127.0.0.1:8000/index.html`
- Live Railway immutable release manifest:
  `http://127.0.0.1:8000/index.html?manifest=https://maps-delivery-production.up.railway.app/v1/maps/manifests/2026-12-16.3/manifest.json`
- Live Railway `current.json` pointer (forward-compatible; selects the 4 V5.1 basemaps by `asset.id`):
  `http://127.0.0.1:8000/index.html?manifest=https://maps-delivery-production.up.railway.app/v1/maps/manifests/current.json`

## URL Parameters

| Parameter | Format | Example | Notes |
|---|---|---|---|
| `manifest` | Relative or `http(s)` URL | `?manifest=./manifest.json` | Supports both full manifests (`assets[]`) and `current.json` pointers |
| `lat`, `lon` (or `lng`), `z` | Decimal degrees & zoom | `?lat=42.0510&lon=-70.1843&z=14` | Overrides hash; invalid values fall back safely |
| `#z/lat/lon` | URL hash | `#8/41.9000/-70.3000` | Updated on `moveend` without reloading |
| `unit` | `ft` or `m` | `?unit=m` | Defaults to `ft`; toggled live via the header buttons |

Unknown query parameters are ignored cleanly without errors.

## Release Documentation

See [docs/maps/nautical-chart.md](../../docs/maps/nautical-chart.md) for full archive checksums, provenance, HTTP `206` bandwidth telemetry, alignment checks, missing-tile behavior, and V5.1 rollback drill evidence.
