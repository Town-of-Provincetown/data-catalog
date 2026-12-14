# PierKeeper `towns` Boundaries & Public Facts Mapping (`#32`)

Inspected revisions in `Town-of-Provincetown/pierkeeper`:
- `origin/prod`: `92738430878bd96e5052392cf13cedeaf1cc8cb3`
- `origin/staging`: `2a7569be21b5dec5fd4504f2341f9935dd10979c`

## Municipal Boundaries (`boundaries.municipal`)

- Source: US Census TIGER/Line 2024 County Subdivisions (`tl_2024_{09,23,25,33,44,50}_cousub.zip` for CT, ME, MA, NH, RI, VT).
- Pipeline (`scripts/towns/build.sh`):
  1. Filters out open-water subdivisions (`COUSUBFP != "00000"`), leaving 1,603 New England municipal features.
  2. Reprojects to `EPSG:4326` (WGS 84), cleans overlapping arcs (`snap-interval=0.00003`), simplifies at 10 m (`new-england.geojson.gz`) and 25 m (`new-england-display.geojson.gz`) with `precision=0.00001`.
  3. On `prod`: retains 5 properties (`geoid`, `name`, `state`, `lsad`, `namelsad`).
  4. On `staging`: additionally intersects `tl_2024_us_coastline.zip` to compute a 6th boolean property (`coastal`).
- Ambiguous Name Disambiguation (`backend/internal/towns/towns.go`):
  - Across the 1,603 New England subdivisions, 255 town names appear in multiple jurisdictions (for example `Falmouth` in MA `2500123105` and ME `2300524495`, or `Warren` across 5 states).
  - Records are keyed canonically by 10-digit Census `geoid`, and `assignSuggestedSlugs` generates collision-free slugs (`name-state`, `name-kind-state`, or `geoid`).
- Cross-reference: `boundaries.reference` (`#16`) provides the Census 500k boundary context for staff GIS workflows.

## Public Authority Facts (`municipality.public-facts`, `staging` only)

- Endpoint: `GET /towns/{geoid}/facts` (`backend/internal/authorityfacts/public.go`), gated by `townGeoidRe` (`^[0-9]{10}$`), visibility (`!town.Hidden || town.IsCustomer`), and TownSheet feature toggle.
- Public filter (`ListPublicAuthorityFactsByTown`): returns only rows where `authority_facts.state = 'approved'`, `authority_fields.is_public = true`, and `authority_fields.state = 'approved'`, grouped into `moorings`, `slips`, `transient`, `launch_ramp`, `office`, and `links`.
- Customer Authorities (e.g., Provincetown `2500155500`) return `isCustomer: true` with empty public fact groups.
- Exclusions: `proposed`/`rejected`/`superseded` facts, internal `quote`/`confidence`/review metadata, non-public field definitions, and internal town research drafts remain excluded from public catalog artifacts.
