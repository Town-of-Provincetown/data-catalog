# Marina Reconstructions and Float Layouts (`marina`, `#18`)

## Scope and Reconciled Register Rows

Per `inventory/gis-register/reconciliation.json` (4 rows routed to `#18`):

| Row Key | Title | Catalog ID | Format | CRS / Units | Status / Availability | Public Disposition |
| --- | --- | --- | --- | --- | --- | --- |
| `gis-reg-18` | MacMillan West float spaces | `harbor.float-layout` | GeoPackage | `EPSG:2249` (`US survey foot`) | `current` / `verified` | Approved non-sensitive geometry (`licensee` column omitted) |
| `gis-reg-19` | Marina 2008 and Flyers field reconstructions | `harbor.reconstruction` | GeoJSON, JSON, MD | `EPSG:2249` (`US survey foot`), `EPSG:26786` (Field B), exported `EPSG:4326` | `current` / `verified` | Approved historical reference polygons with explicit uncertainty notes |
| `gis-reg-23` | Reference point N42 02.891 W070 11.132 | `harbor.float-layout` | GeoJSON | `EPSG:4326` (`degree`) | `current` / `verified` | Approved reference point (`42.0481833333, -70.1855333333`) |
| `gis-reg-25` | Marina Reconstruction project | `harbor.reconstruction` | QGS | `EPSG:4326` (28 layers) | `current` / `verified` | Documented project inventory; retains ephemeral `hand_points` reference and binds `terrain.bathymetry-edited` |

## Technical Notes: Chainage, Units, Reference Point, and Uncertainty

- **Chainage Direction & Units (`harbor.float-layout`):** All stationing in `MacMillan West Float Spaces 2026-10-21.gpkg` (8 spatial layers, 131 features) is measured in **US survey feet** (`EPSG:2249`). `Chainage from bulkhead corner (ft)` starts at `0.0 ft` at the parking-lot bulkhead corner (`E 1013481.40, N 2846350.99`; `42.050962 N, 70.184328 W`) and increases **seaward/southeast** along the west pier edge to `630.0 ft` (`E 1013976.43, N 2845961.38`; `42.049872 N, 70.182528 W`). The `16 MacMillan float edge, 2003` reference point sits at `620.75 ft`. `width_ft` and `depth_ft` (130 ft perpendicular to pier edge) compare the `54 ft grid` layout against the `halfway (2003)` measurements.
- **Reference Point (`gis-reg-23`):** `N42 02.891 W070 11.132` converts from Degrees Decimal Minutes (`42 + 2.891/60 = 42.0481833333`, `-(70 + 11.132/60) = -70.1855333333`) and was reviewed against the 2025 CCS eelgrass survey.
- **Reconstruction Uncertainty (`gis-reg-19`):**
  - *Provincetown Marina 2008:* Extracted vector outline from 2008 sheet C3.1.2 affine-fitted to 7 `EPSG:2249` grid intersections (`0.034 ft` RMS, `0.057 ft` max residual; `0.71 ft` max corner difference between duplicate PDF outlines). Measures drawing fit, not a certified boundary survey.
  - *Flyers Field A:* 2008 sheet C3.1.3 registered to `EPSG:2249` plus a restored 300 ft radius arc (`194.66 ft` arc length, 40 segments, `<0.01 ft` chord sagitta); resolves an older ~200 ft printed label discrepancy in favor of the 2008 outline.
  - *Flyers Field B (2004 Proposed):* Four printed State Plane corners interpreted in **NAD27 Massachusetts Mainland** (`EPSG:26786`, US survey feet) cross-checked against printed geographic labels (direct WGS84 interpretation shifts ~120 ft); source plan is marked *proposed* and current approval is unverified.
- **Privacy Exclusion:** The `licensee` column in `MacMillan West Float Spaces 2026-10-21.gpkg` is strictly omitted from all public artifacts.
