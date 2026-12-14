# PierKeeper `inventory` Harbor Places & Asset Types Mapping (`#34`)

Inspected revisions in `Town-of-Provincetown/pierkeeper`:
- `origin/prod`: `92738430878bd96e5052392cf13cedeaf1cc8cb3`
- `origin/staging`: `2a7569be21b5dec5fd4504f2341f9935dd10979c`

## Harbor Places (`harbor.places`)

- **Backend**: `backend/internal/inventory/` (`tree.go`, `codes.go`, `import.go`, `mutate.go`, `service.go`, `slugs.go`).
  - Tree nodes have `kind` (`group` | `unit`), `rootId`, `parentId`, `path`, `code` (unique per tenant via `inventory_nodes_tenant_code_key`, max 50 chars), `slug` (root only), `sharesLocation`, `geom` (`Point`, `Polygon`, `MultiPolygon`), `traits`, `capacity` / `unlimited`, `held`, `taken`, `openCount`, `totalCount`, and `markerPoint`.
  - `RollUp` aggregates `OpenCount`, `TotalCount`, `Held`, and `Unlimited` only across active units whose every ancestor is active (retired nodes report 0/0).
  - `Prune(..., publicOnly=true)` removes retired nodes and subtrees; `Holder` (`PermitID`, `PermitNumber`, `Name`, `PeriodEnd`) is populated strictly on admin reads and never returned by `/api/v1/inventory/available` or `/api/v1/inventory/by-slug/{slug}`.
- **Frontend**: `web/src/inventory/` (`mapLayer.ts`, `importParse.ts`, `tree.ts`) and `web/src/map/` (`PermitMapEditor.tsx`, `LocationPicker.tsx`, `harborLayers.ts`).
  - `LocationPicker.tsx` captures harbor center/zoom (`DEFAULT_LOCATION` New England coast) for municipality onboarding.
  - `importParse.ts` infers `code`, `type`, `location`, and `gps` columns for staff CSV imports without storing personal holder columns in public catalog outputs.

## Asset Types & `prod` vs `staging` Comparison (`harbor.asset-types`)

- **`prod`**:
  - Inventory `group`/`unit`, waterfront `structures` (`pier_deck`, `finger_pier`, `floating_dock`, `wave_attenuator`, `building`, `other` with `baseElevationM`/`topElevationM`), harbor zones (`approved`, `harbors`, `restricted`, `mooring_field`, `permit_areas`), `moorings` + `mooring-circles`, and display-only survey overlays (`eelgrass`, `mooring_blocks`).
- **`staging` additions**:
  - `patons` (CG-2554 Private Aids to Navigation with status `unchecked`, `on_station`, `off_station`, `missing`, `damaged`).
  - `mooring_field_definitions` (tenant custom field types `text`, `textarea`, `number`, `boolean`, `select`, `date`).
  - `mooring_inspections` & `ObservedPositionOverlay` (renders observed GPS point + accuracy ring for admin review without modifying `moorings` or `moorings-pt`).
  - Inventory photo manager and soft-delete/restore workflows.

## Cross-Survey Separation Guarantee

- Cross-referenced upstream sources `harbor.mooring-evidence` / `harbor.field-design` (`#17`) and `infrastructure.asset-registry` (`#28`) are referenced in `dependencies.json` strictly for lineage. Planning drafts and field evidence are never promoted into operational assigned moorings or permitted inventory units.
