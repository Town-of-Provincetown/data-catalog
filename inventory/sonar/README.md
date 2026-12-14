# `sonar` (`#15`) — Sidescan Mosaics, Tracklines, and Acoustic Target Revisions

- **Scope**: Reconciles the 4 staff GIS register rows routed to `#15` (`gis-reg-04`, `gis-reg-05`, `gis-reg-06`, `gis-reg-07`) plus supplementary static map prints (`supp-maps`).
- **Upstream link**: `survey.harbor-delivery` (`2026-12-14.1`, owned by `bathy` `#14`).

## Owned Products

| Catalog ID | Edition | Role / Dist | Status | Consumers | Notes |
| --- | --- | --- | --- | --- | --- |
| `survey.sidescan` | `2026-12-14.1` | `source` / `metadata` | `candidate` | `sonar`, `qgis`, `surveys` | 850 kHz HF mosaic (`22801x26145`), 550 kHz LF mosaic (`22931x26295`), and `302` individual swath GeoTIFFs (`151` LF + `151` HF) in `EPSG:6348` |
| `survey.targets` | `2026-12-14.1` | `source` / `metadata` | `candidate` | `sonar`, `qgis`, `surveys` | Acoustic targets across `rev0` (`796`), `extra_rev0` (`33`), and `rev1` (`828`) plus `815` GeoTIFF snippets, `799` JPGs, `794` KMZs, and Excel/PDF reports |

## Sidescan Imagery Inventory (`survey.sidescan`)

1. **Full-Harbor Mosaics (`gis-reg-06`, `2025` rev1, `EPSG:6348`, `~0.10 m` resolution)**:
   - **850 kHz High-Frequency (`2025_Ptown_Harbor_HF_rev1.tif`)**: `22,801 x 26,145` pixels, `351.9 MB` TIFF + `610.9 MB` `.ovr` pyramid, extent `E [401393.0, 403673.066]`, `N [4654266.518, 4656881.0]`.
   - **550 kHz Low-Frequency (`2025_Ptown_Harbor_LF_rev1.tif`)**: `22,931 x 26,295` pixels, `391.9 MB` TIFF + `610.9 MB` `.ovr` pyramid, extent `E [401380.0, 403673.082]`, `N [4654264.506, 4656894.0]`.
2. **Individual Trackline Swaths (`gis-reg-04`, `2025-10`, `EPSG:6348`)**:
   - `302` GeoTIFF rasters (`906` files with `.tfw`/`.prj` sidecars, `~1.78 GB`): **`151`** 550 kHz swaths and **`151`** 850 kHz swaths.
   - Survey statistics (`Survey Numbers.txt`): `232` survey lines (`128` on `2025-10-07`, `104` on `2025-10-10`), `8:18` total acquisition time, `5.50 kn` average speed, `78.9 linear km`, `2.6 km2` swept area.
3. **Static Map Prints (`supp-maps`, outside primary register)**:
   - `26` static PDF/JPEG/PNG/PPTX figures (2014/2025 sidescan, bathymetry, eelgrass, jurisdiction, Town Landings, and datum diagrams) retained for visual reference only.

## Acoustic Target Revisions & Redaction (`survey.targets`)

Target point shapefiles (`EPSG:6348`, 25–33 attributes including `Name`, `Desc`, `CSFFile`, `SonarFile`, `UClass1`, `UClass2`, `TLength`, `TWidth`, `Shadow`, `THeight`, `PingNum`) reconcile cleanly across the 2025-11 delivery and 2026-06 supplements:

| Classification (`UClass2`) | `rev0` (`2025-11`) | `extra_rev0` (`2026-06`) | `rev1` (`2026-06-02`) | Delta (`rev1 - rev0`) |
| --- | ---: | ---: | ---: | ---: |
| `single block - rectangle` | 516 | 31 | 547 | +31 |
| `unknown` | 179 | 0 | 179 | 0 |
| `double block - rectangle` | 39 | 0 | 39 | 0 |
| `mooring line` | 26 | 0 | 26 | 0 |
| `tires` | 18 | 0 | 18 | 0 |
| `single block - irregular` | 4 | 0 | 4 | 0 |
| `single block - round` | 4 | 0 | 4 | 0 |
| `clutter` | 4 | 0 | 3 | -1 |
| `wreck` | 3 | 2 | 5 | +2 |
| `triple block - rectangle` | 2 | 0 | 2 | 0 |
| `Anchor` | 1 | 0 | 1 | 0 |
| **Total** | **796** | **33** | **828** | **+32** |

- **Privacy & operational safety**: Operational target coordinates (`Latitude`, `Longitude`, projected point geometries) and per-target snippet artifacts (`815` GeoTIFFs, `799` JPGs, `794` KMZs, Excel/PDF target catalog reports) remain restricted in authorized Town GIS storage and are never committed to Git.
