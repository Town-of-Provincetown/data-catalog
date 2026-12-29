# `bathy` (`#14`) — CCS 2025 Harbor Survey Delivery & Bathymetry Grid Variants

- **Scope**: Reconciles the 3 staff GIS register rows routed to `#14` (`gis-reg-01`, `gis-reg-02`, `gis-reg-15`) plus supplementary survey contract/admin records (`supp-survey-admin`).

## Current decision · 2026-12-14.2

[Owner decision #14](https://github.com/Town-of-Provincetown/data-catalog/issues/14) resolves the review flags in the original release. The Town cleared **only the original 50 cm CCS GeoTIFF** for public redistribution. Keep the working derivative, external overview, administrative records and full survey archive separate. The working copy adds seven overviews. The original edit notes remain unavailable.

The [survey reference](editions/2026-12-14.2/terrain.bathymetry-survey.json) and [working record](editions/2026-12-14.2/terrain.bathymetry-edited.json) are the next-edition records for the release owner. They supersede metadata without changing raster bytes. They remain candidates outside the frozen index. The complete delivery is still controlled. No direct raster download is advertised. Include these records under their respective product IDs when building the next index. Keep the release manifests pinned until then.

Request the original from Provincetown Harbormaster GIS using the filename, delivery date and digest in the [public comparison](https://raw.githubusercontent.com/Town-of-Provincetown/data-catalog/v1.0.0/inventory/bathy/comparison.json). Run `python3 products/bathy/verify_source.py /path/to/raster.tif` locally before use. The verifier rejects the same-named derivative. Keep the original in approved storage outside Git.

| Project | Existing representation to preserve |
| --- | --- |
| Main harbor QGIS and Marina Reconstruction | April 13 working derivative for display and hillshade |
| Original CCS project and retired QField archive | Original survey representation. Keep the archive inactive. |
| MacMillan terrain and marine | Retain the existing pier crop. Use the original grid as the authority for future elevation checks. |

## Published decision · 2026-12-29.1

The Harbormaster confirmed on December 29, 2026 that the original survey is public data. Edition `2026-12-29.1` of `terrain.bathymetry-survey` shows it as public in the catalog. The record stays a `candidate` because its parent, the full delivery, is still controlled and the raster has no public download yet.

## Frozen v1.0.0 inventory

| Catalog ID | Edition | Role / Dist | Status | Consumers | Notes |
| --- | --- | --- | --- | --- | --- |
| `survey.harbor-delivery` | `2026-12-14.1` | `source` / `metadata` | `candidate` | `bathy`, `sonar`, `qgis` | Full 2025 CCS Harbor Survey delivery (`6,877` files, `~5.60 GiB`, delivered `2025-11-19`) + `2026-06` mooring-target supplements |
| `terrain.bathymetry-survey` | `2026-12-14.1` | `source` / `metadata` | `candidate` | `bathy`, `terrain`, `marine`, `qgis`, `surveys` | Original 50 cm Float32 GeoTIFF (`4608 x 4864`, `EPSG:6348`, `NAVD88 m`, `1` IFD, `89,712,367` bytes) |
| `terrain.bathymetry-edited` | `2026-12-14.1` | `working` / `metadata` | `candidate` | `bathy`, `terrain`, `qgis` | Same-named working copy rewritten `2026-04-13T16:00:53Z` (`120,650,393` bytes, `8` internal TIFF IFDs) |

## Read-Only Source vs. Working Bathymetry Comparison

A read-only full-band and TIFF IFD comparison (`inventory/bathy/comparison.json`) between the immutable CCS source GeoTIFF (`gis-reg-02`) and the `2026-04-13` rewritten working GeoTIFF (`gis-reg-15`) established:

- **Grid geometry & CRS**: Identical `4608 x 4864` Float32 grid in `EPSG:6348` (`NAD83(2011) / UTM zone 19N`, `metre`), origin `(401380.0, 4656764.0)`, `0.5 m` cell size, nodata `-99999.0`.
- **Full-resolution Band 1 pixels**: Across all `22,413,312` cells (`9,794,977` valid, `12,618,335` nodata), the source and working arrays are **bit-for-bit identical** (`0` mask differences, `0` nonzero pixel deltas, identical GDAL Band 1 checksum `16770`, min `-19.0796 m`, max `-0.1886 m`, mean `-6.1760 m`, std `3.5829 m`).
- **Structural difference**: The source GeoTIFF has `1` TIFF IFD (`4608x4864`) with pyramids in an external `.tif.ovr` sidecar (`30,938,677` bytes), whereas the `2026-04-13` working copy embeds **7 internal reduced-resolution IFDs** (`2304x2432` down to `36x38`), accounting for the `~30.94 MB` file size increase (`89,712,367` -> `120,650,393` bytes) and distinct SHA-256 (`8cd939c5...` vs `e04963d7...`).
- **Vertical datum verification**: Sampling valid cells near MacMillan Pier against the MacMillan `ccsBathy` fixture (which is shifted by `NAVD88_IN_MLW = 4.95 ft`) confirms the CCS 50 cm GeoTIFF elevations are in **`NAVD88` metres (positive up)** within `0.02 m` (consistent with `macmillan/pipeline/build_terrain.py` assuming `NAVD88 m` for `--local-ccs`).
