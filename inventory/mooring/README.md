# Mooring Evidence and Field Design Survey (`mooring`, `#17`)

## Scope and Reconciled Register Rows

Per `inventory/gis-register/reconciliation.json` (7 rows routed to `#17`):

| Row Key | Title | Catalog ID | Format | CRS | Status / Availability | Public Disposition |
| --- | --- | --- | --- | --- | --- | --- |
| `gis-reg-16` | Flyers boats GPS places | `harbor.mooring-evidence` | KMZ | `EPSG:4326` | `current` / `verified` | **Excluded** (third-party GPS export, unverified redistribution rights) |
| `gis-reg-17` | LynxLog property points | `harbor.mooring-evidence` | CSV | `EPSG:4326` | `current` / `verified` | **Excluded** (314 rows with personal contacts, billing balance, and vessel registration PII) |
| `gis-reg-21` | Mooring Redesign study boundary | `harbor.field-design` | GeoPackage | `EPSG:2249` | `current` / `verified` | Schema/lineage modeled in synthetic fixture (`1` polygon `study_boundary`) |
| `gis-reg-22` | Online mooring data export and points | `harbor.mooring-evidence` | CSV, GeoPackage | `EPSG:4326` | `to-review` / `verified` | **Excluded** (503 CSV rows / 207 cols, 523 GPKG points; contacts, credentials, operational assignments) |
| `gis-reg-31` | Mooring Truth Project and Mooring Field Areas projects | `harbor.field-design` | QGZ | `EPSG:4326`, `EPSG:6348` | `current` / `external` | **Excluded** (Mooring Truth 9-layer project has 1 broken external GeoPackage link `ptown_moorings_20251204.gpkg`; Mooring Field Areas has 54 layers) |
| `gis-reg-32` | Mooring field areas draft and parcelization | `harbor.field-design` | GeoPackage | `EPSG:2249`, `EPSG:6348` | `current` / `external` | **Excluded** (`draft_field_areas` 2 features `EPSG:2249`; `mooring_parcels`/`mooring_anchor_centroids` 21+21 features `EPSG:6348` include `holder` column; pre-decision draft only) |
| `gis-reg-33` | Other mooring KML, KMZ and GeoJSON | `harbor.mooring-evidence` | KML, KMZ, GeoJSON | `EPSG:4326` | `to-review` / `external` | **Excluded** (unreviewed external exports including 0-byte `Rental Mooring Fields.geojson`, MyMaps KML + GPS audit CSV, and meeting OM KML/QGS/CSVs) |

## Multi-Revision Redacted Lineage

`harbor.mooring-evidence` demonstrates a two-edition protected lineage chain:
1. `2026-12-14.0`: `status: "excluded"`, `distribution.kind: "metadata"`, representing the withheld pre-redaction mooring export baseline (`gis-reg-16, 17, 22, 33`).
2. `2026-12-14.1`: `status: "approved"`, `synthetic: true`, `supersedes: {"id": "harbor.mooring-evidence", "edition": "2026-12-14.0"}`, publishing only the redacted disposition table (`products/mooring/data/mooring_evidence_sources.json`) with zero PII or operational coordinates.

## Key Findings & `needs-owner-input`

1. **Zero Vessel/Permit/Holder PII Policy:** All raw exports (`gis-reg-17`, `gis-reg-22`, `gis-reg-32` parcelization `holder` column, `gis-reg-33`) are strictly withheld from public catalog artifacts. Only synthetic/redacted metadata and schema fixtures (`synthetic: true`) are committed under `products/mooring/data/`.
2. **Broken External Reference (`gis-reg-31`, `needs-owner-input`):** The Mooring Truth `.qgz` project references `ptown_moorings_20251204.gpkg|layername=moorings` via an unresolved external shortcut outside the controlled library.
3. **Zero-Byte & Unreviewed Imports (`gis-reg-22`, `gis-reg-33`, `needs-owner-input`):** `Rental Mooring Fields.geojson` is 0 bytes on disk; `gis-reg-22` and `gis-reg-33` remain `to-review` awaiting steward clearance or retirement.
4. **No Promotion of Planning Drafts:** Pre-decision planning boundaries and parcelizations (`harbor.field-design`) are strictly separated from operational mooring assignments (`harbor.places` / `harbor.permit-reference`).
