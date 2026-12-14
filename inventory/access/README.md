# Chapter 91 Waterfront Access Reference (`access`, `#19`)

## Scope and Reconciled Bindings

Per `inventory/gis-register/reconciliation.json` (`gis-reg-30` plus supplementary Chapter 91 / Shared Shoreline / Harbor Line folders):

| Asset | Format / Count | CRS | Disposition |
| --- | --- | --- | --- |
| `Chapter 91.qgz` | QGZ (5 layers) | `EPSG:26986` | Project inventory documented (Google Satellite XYZ, HHW Schofield, TownLandings, `parcels20`, 1939 Harbor Line) |
| `TownLandings.shp` | Shapefile (14 LineStrings) | `EPSG:6492` (`NAD83(2011) / MA Mainland ftUS`) | **Cleared** (`products/access/data/town_landings_sample.geojson`, `Id` and `TLnumber` only) |
| `Provincetown_HHW_Schofield.shp` | Shapefile (399 LineStrings) | `EPSG:26986` (`metre`) | Metadata reference; historical Schofield high-water line |
| `provinctownharbor_1939.shp` | Shapefile (51 LineStrings) | `EPSG:26986` (`metre`) | Metadata reference (`TYPE`: `Armored`, `Estimated`, null) |
| `parcels25/parcels20.shp` | Shapefile (2,383 Polygons) | `EPSG:2249` (`US survey foot`) | **Exact SHA-256 duplicate** of `property.parcels` (`gis-reg-12`) across all 8 sidecar files (`parcels20.{shp,dbf,shx,prj,cpg,sbn,sbx,shp.xml}`); linked via `reads` rather than republished |
| `Chapter_91.shp` | Shapefile (2,379 Polygons) | **Missing `.prj`** | **Excluded** — unprojected/missing `.prj` (extent `0..1,023,658.69`, `0..2,857,804.73`) and contains `licensee` and `note` columns |
| `Chapter91Rex.xlsx`, `Chapter91Status_History.xlsx`, `Public_Access_CH91_Tableformapping_Updated.xlsx` | 3 Excel workbooks (222 / 353 / 193 rows) | Tabular | **Restricted** — contain owner/licensee names, mailing addresses, and unapproved Harbor Committee case notes |
| Shared Shoreline `1127_geocoded_final.gpkg` | GeoPackage (82 Points) | `EPSG:4326` | **Excluded** — contains public-access signage/amenity columns alongside `License #` and `Issued To` licensee fields (`needs-owner-input` for redaction) |
| Harbor Line Historical Research & MA Harbor Lines Atlas | Static web/atlas & research PDFs/GeoJSON | `EPSG:4326` | Supplementary historical context; non-regulatory |

## Explicit Legal Disclaimer

**No geometric intersection, parcel overlay, shoreline comparison, or landing centerline in `coast.access-reference` constitutes a legal determination of Massachusetts Chapter 91 jurisdiction, public access rights, tideland boundaries, or license compliance.**
