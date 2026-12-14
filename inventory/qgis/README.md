# Harbor QGIS Project and Field Archive Survey (`qgis`, `#20`)

## Owner-approved scope

The [V1 decision](https://github.com/Town-of-Provincetown/data-catalog/issues/20) and [V2 assignment](https://github.com/Town-of-Provincetown/data-catalog/issues/60) leave three retired QField bindings and the temporary session layer untouched. Do not investigate, restore, remove, repoint or migrate them. Moorings are separately deferred under [#17](https://github.com/Town-of-Provincetown/data-catalog/issues/17) and [#54](https://github.com/Town-of-Provincetown/data-catalog/issues/54). Chapter 91 is outside the project scope as recorded in [#38](https://github.com/Town-of-Provincetown/data-catalog/issues/38).

Use [scope.json](scope.json) with the exact CSV digest it identifies. The 55 rows remain historical evidence. Exclude 4 deferred bindings and 10 mooring rows, leaving 41 rows including the group container. Apply the exclusions to these bindings only. The standalone sonar and eelgrass datasets keep their own access policies. Do not infer migration permission from a row in the original inventory.

The [bathymetry decision](../bathy/README.md) establishes the original 50 cm survey as authoritative. Keep the main project and Marina Reconstruction on their existing working derivative. No field synchronization or project edits are part of V1.

## Scope and Reconciled Register Rows

Per `inventory/gis-register/reconciliation.json` (3 rows routed to `#20`), verified strictly read-only via XML extraction inside `.qgz`/`.qgs` archives without modifying any project files:

| Row Key | Title | Catalog ID | Format | CRS / Scale | Status | Disposition |
| --- | --- | --- | --- | --- | --- | --- |
| `gis-reg-26` | Pier and Harbor QGIS Project (main) | `projects.harbor` | QGZ | `EPSG:4326` (55 layers) | `current` | **Approved redacted layer dependency table** (`products/qgis/data/qgis_layer_dependencies.csv`) |
| `gis-reg-24` | Earlier QGIS project versions | `projects.harbor` | QGS, QGZ | Mixed (18 archived files, `2025-12` to `2026-10`) | `superseded` | **Excluded** — pre-reorganization relative paths do not resolve |
| `gis-reg-27` | QField package (Provincetown Harbormaster) | `projects.harbor` | QGS, GeoPackage, GeoTIFF, KAP | `EPSG:6348` (18 files, `2,091,129,423` bytes / `~1.95 GiB`; 25 layers) | `superseded` | **Excluded** — retired `2026-12-02` for historical reference only; 16 file/GPKG layers fail to resolve locally (plus 1 remote WMS = 17 non-local dependencies) |

## Active Main Project Dependency Breakdown (55 Layers)

Extracted read-only from `Pier and Harbor QGIS Project 2026.12.01.qgz` (`EPSG:4326`):

- **Source-tier local layers (`12`):** `NOAA 13249_1` (`chart.archive`), HF & LF 2025 sidescan mosaics (`survey.sidescan`), 7 layers from `Habitat.gdb` (`coast.habitat`), and 2 US Census 2025 1:500k boundary shapefiles (`boundaries.reference`).
- **Working-tier local layers (`12`):** `2025_PtownH_bathy_50cm_rev0` & `Hillshade` (`terrain.bathymetry-edited`), 8 layers from `MacMillan West Float Spaces 2026-10-21.gpkg` (`harbor.float-layout`, licensee column excluded in catalog), and 2 layers from `Provincetown_Marina_Reconstructed_2008.geojson` (`harbor.reconstruction`).
- **Retired QField-copy bindings (`3`, excluded):** Both sonar target layers (`Sonar targets - 2025 CCS`, `2025 CCS Sonar Targets` -> `survey.targets`) and `2025 CCS Eelgrass Boundaries` (`coast.eelgrass-survey`) inside the active `2026.12.01` project still point to GeoPackage copies bundled inside the retired QField package instead of source-tier holdings.
- **Restricted working & external mooring layers (`10`):** 9 layers (`LynxLog` CSV + 8 sublayers of `My Places 12.04.2025.kmz` -> `harbor.mooring-evidence`) plus 1 external draft layer (`Draft field areas` -> `harbor.field-design`); all raw mooring/PII data remains excluded from public distribution.
- **Public XYZ/WMS imagery layers (`16`):** 5 orthoimagery services (`imagery.aerial`: MassGIS 2021/2023/2025, USGS 2019, Wayback 2025-03-18) and 11 satellite/Wayback services (`imagery.satellite`: Google Satellite + 10 Wayback tiles). Reconciled under `#36` and linked in `dependencies.json:reads` as remote tile services without local raster redistribution.
- **Group container (`1`):** `Bathymetry` layer group.
- **Unresolved ephemeral layer (`1`, excluded):** `hand_points` (`mfe101_points.geojson`) points to an ephemeral local-agent session directory outside the GIS library and will break when that session directory clears.

## Active Project Styles, Joins, Forms, and Print Layouts

Read-only XML inspection of `Pier and Harbor QGIS Project 2026.12.01.qgz` (`Pier and Harbor QGIS Project 2026.qgs` + auxiliary `NpFCWH_styles.db`):

- **Styles (`54` embedded default layer styles, `0` external `.qml` references):** `54` non-group layers declare a single default style in `map-layer-style-manager` (`29` vector `renderer-v2`: `20` `singleSymbol`, `5` `categorizedSymbol`, `3` `embeddedSymbol`, `1` `RuleRenderer`; `21` `rasterrenderer`: `16` `singlebandcolordata`, `2` `multibandcolor`, `1` `paletted`, `1` `singlebandpseudocolor`, `1` `hillshade`; plus `4` non-spatial KMZ folder-table layers with `renderer = none`). Embedded `NpFCWH_styles.db` contains `stylemetadata = 1` and `0` custom symbols, colorramps, or label settings.
- **Joins & Relations (`0`):** `0` `<vectorjoins>` across all 55 maplayers and `0` project `<relations>`.
- **Attribute Forms (`33` autogenerated, `0` custom):** All `33` vector layers use `editorlayout = generatedlayout`; `0` custom `<editform>` UI files and `0` custom `<attributeEditorForm>` definitions.
- **Print Layouts (`0`):** `<Layouts>` contains `0` `<Layout>` definitions in the active `.qgz`.

## Bathymetry Binding Comparison (Original vs. Edited)

| Project / Package | Project CRS | Layers | Bathymetry Target | Bytes / IFDs / SHA-256 Prefix |
| --- | --- | ---: | --- | --- |
| Main project (`2026.12.01.qgz`, `gis-reg-26`) | `EPSG:4326` | 55 | `terrain.bathymetry-edited` (working tier, rewritten `2026-04-13`) | `120,650,393` bytes, 8 IFDs, `e04963d74a41ad63` |
| Marina Reconstruction (`2026.12.01.qgs`, `gis-reg-25`) | `EPSG:4326` | 28 | `terrain.bathymetry-edited` (working tier, rewritten `2026-04-13`) | `120,650,393` bytes, 8 IFDs, `e04963d74a41ad63` |
| Retired QField cloud project (`gis-reg-27`) | `EPSG:6348` | 25 | `terrain.bathymetry-survey` (bundled QField copy matching CCS source) | `89,712,367` bytes, 1 IFD, `8cd939c52e82bfda` |
| Original CCS project (`gis-reg-24` / `gis-reg-01`) | `EPSG:6348` | 8 | `terrain.bathymetry-survey` (source tier CCS delivery) | `89,712,367` bytes, 1 IFD, `8cd939c52e82bfda` |

## Redaction & Privacy Guarantee

All internal library directory names, local filesystem paths, user directories, and session UUIDs are completely omitted from committed files.
