# `habitat` (`#16`) — Ecology, Boundaries, and Historical Chart References

- **Scope**: Reconciles the 5 staff GIS register rows routed to `#16` (`gis-reg-03`, `gis-reg-08`, `gis-reg-10`, `gis-reg-11`, `gis-reg-14`) plus supplementary Conservation/Eelgrass (`supp-eelgrass`) and partner GIS (`supp-partner-gis`) collections.

## Owned Products

| Catalog ID | Edition | Role / Dist | Status | Consumers | Notes |
| --- | --- | --- | --- | --- | --- |
| `coast.habitat` | `2026-12-14.1` | `source` / `reference` | `approved` | `habitat`, `marine`, `qgis` | Northeast Ocean Data Portal `Habitat.gdb` (`7` regional layers, `EPSG:4269` / `EPSG:3438`, `~92.8 MB` with metadata PDFs) |
| `coast.eelgrass-survey` | `2026-12-14.1` | `source` / `metadata` | `candidate` | `habitat`, `marine`, `qgis` | Local 2025 CCS eelgrass boundary **lines** (`9` `LineString` features, `EPSG:6348`); distinct from MassDEP statewide polygons |
| `boundaries.reference` | `2026-12-14.1` | `source` / `reference` | `approved` | `habitat`, `towns`, `qgis` | US Census 2025 1:500k (`cb_2025_us_county_500k`, `cb_2025_us_cousub_500k`) + NPS Cape Cod National Seashore (`EPSG:26986`) |
| `chart.archive` | `2026-12-14.1` | `source` / `metadata` | `candidate` | `habitat`, `chart`, `qgis` | Static NOAA Chart `13249_1.KAP` (Edition `13`, `2007-04-01`, NTM `2010-03-06`); **strictly non-navigational historical delivery** |

## Empirical Inventory Details

1. **Northeast Ocean Data `Habitat.gdb` (`gis-reg-11`, `coast.habitat`)**:
   - `CoastalWetlands` (`14,791` MultiPolygons, `EPSG:4269`), `ShellfishHabitat` (`5,350` MultiPolygons, `EPSG:4269`), `usSEABEDDataQuality` (`49,257` Points, `EPSG:4269`), `EelgrassMeadows` (`6,633` MultiPolygons, `EPSG:4269`), `HistoricalEelgrassExtent` (`6` MultiPolygons, `EPSG:4269`), `GlacialMoraine_NE_Portal` (`18` MultiPolygons, `EPSG:3438`), `GlacialMoraine_RICRMC` (`14` MultiPolygons, `EPSG:3438`), accompanied by regional metadata PDFs/HTML.
2. **Local CCS Eelgrass Survey vs. Statewide Polygons (`gis-reg-03`, `coast.eelgrass-survey`)**:
   - `2025_Ptown_Eelgrass_rev0.shp` (`EPSG:6348`) contains **`9` `LineString` boundary segments** (`Name` in `Eelgrass_East`, `Eelgrass_West`, `Eelgrass_FarWest`; `Desc_` in `Mapped`, `Unmapped`) delineating surveyed meadow boundaries in Provincetown Harbor.
   - Kept strictly distinct from statewide MassDEP eelgrass polygons (`coast.eelgrass-state` owned by `marine` `#25`).
3. **Reference Boundaries (`gis-reg-08`, `gis-reg-14`, `boundaries.reference`)**:
   - **US Census 2025 1:500k**: `cb_2025_us_county_500k` (`3,235` polygons; Barnstable County `GEOID=25001`) and `cb_2025_us_cousub_500k` (`36,360` polygons; Provincetown town `GEOID=2500155500`, `COUSUBNS=00618258`, `ALAND=25,081,515`, `AWATER=20,196,904`) in `EPSG:4269`.
   - **NPS Cape Cod National Seashore**: `1` multipart polygon (`44,305.69` acres / `~179,298,750 m2`, `EPSG:26986`, GeoPackage/Shapefile/GeoJSON; dataset release `2026-04-22`, `DATE_EDIT=2026-04-02`, Pub. L. 87-126). Administrative interpretation only — not for legal title, survey, or permitting determinations.
4. **Historical NOAA Chart 13249 KAP (`gis-reg-10`, `chart.archive`)**:
   - `13249_1.KAP` (`10,961 x 9,338` BSB v3.0 raster, `3,055,377` bytes, Edition `13` dated `2007-04-01`, Notice to Mariners `13.122` dated `2010-03-06`, 1:20,000 scale, Global Mercator GCPs, soundings in feet MLLW).
   - Delivered inside the 2025 CCS QGIS package solely as a static background layer; NOAA retired BSB/RNC raster charts and live nautical display is served separately via NOAA ENC PMTiles (`basemap.nautical` in `chart` `#31`). **Explicitly non-navigational.**
5. **Supplementary Folders Outside Primary Register**:
   - `supp-eelgrass` (Conservation & Environment eelgrass research literature, MOA drafts, Stage Harbor test scans, `Dynamic_Grid_2.tif`, and CCS KML/KMZ drafts) and `supp-partner-gis` (neighboring Town of Wellfleet and UMass Boston Urban Harbors Institute deliverables) remain non-authoritative reference holdings outside V1 production datasets.
