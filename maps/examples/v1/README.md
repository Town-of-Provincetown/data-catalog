# Map Manifest v1 Examples & Negative Fixtures

These files illustrate version 1 map asset manifests defined by [`maps/schema/v1/manifest.schema.json`](../../schema/v1/manifest.schema.json) and validated by `python -m maps.validate`. Every valid example references frozen V1 catalog records (`2026-12-14.1`) without modifying any V1 baseline files.

## Valid Examples

| File | Asset Kind(s) | Delivery Mode | Referenced Frozen V1 Parent(s) | Notes |
| --- | --- | --- | --- | --- |
| [`vector-nautical.manifest.json`](vector-nautical.manifest.json) | `vector` (`pmtiles`) | `hosted` | `basemap.nautical@2026-12-14.1` | Protomaps New England basemap plus NOAA ENC shoals and detail layers in `MLLW` (`1983-2001`, meters positive down) with mandatory `"Not for navigation"` warnings. |
| [`raster-imagery.manifest.json`](raster-imagery.manifest.json) | `raster` (`xyz`) | `direct` | `imagery.satellite@2026-12-14.1`, `imagery.aerial@2026-12-14.1` | Direct-access public WMTS/ArcGIS `{z}/{y}/{x}` templates preserving `rights.redistribution: "prohibited"` (never re-hosted). |
| [`raster-elevation.manifest.json`](raster-elevation.manifest.json) | `raster` (`terrarium`, `pmtiles`) | `hosted` | `terrain.topobathy@2026-12-14.1` | Fused USGS 3DEP, NOAA CUDEM, and cleared pier crop derivative in `NAVD88` (`1988`, positive up); strictly excludes restricted CCS originals. |
| [`numeric-grid-flood.manifest.json`](numeric-grid-flood.manifest.json) | `numeric_grid` (`int16-grid`) | `hosted` | `flood.reach@2026-12-14.1` | Authentic 512×384 `Int16` connected-water reach grids (`core` 31.25 ftUS and `town` 62.5 ftUS, `EPSG:2249`, `NAVD88` ft, `nodata: -32768`). |

### Placeholder & Checksum Disclosure

- **Illustrative hosted URLs**: All `hosted` examples use RFC 2606 domain `https://maps.example.org/v1/maps/editions/<asset_id>/<edition>/<filename>` and `"status": "example"` until Milestone 5 storage and delivery services publish live immutable URLs.
- **Unbuilt archives**: In `vector-nautical.manifest.json` and `raster-elevation.manifest.json`, `size_bytes: 0` and the SHA-256 of empty bytes (`e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855`) are explicit placeholders indicating the PMTiles and Terrarium archives have not yet been built by downstream map builders.
- **Verified numeric grid hashes**: In `numeric-grid-flood.manifest.json`, `size_bytes: 393216` and both SHA-256 digests (`5f7a0c72...` for `core` and `d3ba4d71...` for `town`) match the verified `reach_baseline_core.bin` and `reach_baseline_town.bin` binaries inspected in the MacMillan Digital Twin (`ce8cd11f`) and Harbormaster Forecast fixtures.
- **Direct imagery templates**: In `raster-imagery.manifest.json`, all three provider URL templates match the verified public endpoints documented in `imagery.satellite@2026-12-14.1` and `imagery.aerial@2026-12-14.1`.

## Invalid Rejection Fixtures (`invalid/`)

Each fixture in [`invalid/`](invalid/) isolates a single mandatory policy or geometric failure enforced by `python -m maps.validate`:

| File | Violated Rule |
| --- | --- |
| [`invalid/invalid-bounds.manifest.json`](invalid/invalid-bounds.manifest.json) | Reversed longitudes (`west > east`) and out-of-range latitude (`north > 90`). |
| [`invalid/missing-vertical-datum.manifest.json`](invalid/missing-vertical-datum.manifest.json) | Height/reach numeric grid omits mandatory `vertical_datum`. |
| [`invalid/restricted-parent.manifest.json`](invalid/restricted-parent.manifest.json) | Public manifest references restricted catalog parent `terrain.bathymetry-survey@2026-12-14.1`. |
| [`invalid/hosted-prohibited-redistribution.manifest.json`](invalid/hosted-prohibited-redistribution.manifest.json) | Hosted asset attempts to re-host `imagery.aerial@2026-12-14.1` (`redistribution: "prohibited"`). |
| [`invalid/candidate-parent.manifest.json`](invalid/candidate-parent.manifest.json) | Public manifest references unapproved candidate metadata record `chart.archive@2026-12-14.1`. |
| [`invalid/missing-hosted-checksum.manifest.json`](invalid/missing-hosted-checksum.manifest.json) | Hosted asset omits required `sha256` and `size_bytes`. |

## Quick Verification

```sh
python -m maps.validate \
  maps/examples/v1/vector-nautical.manifest.json \
  maps/examples/v1/raster-imagery.manifest.json \
  maps/examples/v1/raster-elevation.manifest.json \
  maps/examples/v1/numeric-grid-flood.manifest.json
```
