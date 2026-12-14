# V2 Disjoint Writable Path Boundaries

Confirmed writable scopes across all V2 issues (`#38`–`#71`, `#113`).

## Reserved & Immutable Paths

- **Immutable:** `data-catalog/releases/v1/**`, `data-catalog/migrations/v2/baseline/**`
- **MacMillan shared/generated/deploy (`#68`):** `macmillan/src/main.ts`, `macmillan/src/core/**`, `macmillan/src/ui/controls.ts`, `macmillan/public/data/**`, build & `.github/workflows/**`
- **PierKeeper shared/API/deploy (`#69`):** `pierkeeper/openapi/**`, `pierkeeper/packages/core/**`, `pierkeeper/backend/internal/api/{router,gen}.go`, `pierkeeper/web/src/map/MapFrame.tsx`, build & deploy configs
- **Harbor Tools index & link checks (`#70`):** `tools/index.html`, `tools/docs/embed-views.md`, `tools/.github/workflows/**`
- **No parallel edits to deployment configuration** across any consumer ticket.

## Per-Issue Write Scopes

| Issue | State | Role | Exclusive Writable Paths |
| --- | --- | --- | --- |
| #38 | `OPEN` | `baseline-owner` | `data-catalog/migrations/v2/baseline/**`, `data-catalog/tests/consumer/**` |
| #39 | `OPEN` | `consumer-migration` | `tools/water-level/**` |
| #40 | `OPEN` | `consumer-migration` | `tools/wind-and-tide/**` |
| #41 | `OPEN` | `consumer-migration` | `tools/bid-manager/**` |
| #42 | `OPEN` | `consumer-migration` | `tools/lex-lean/**` |
| #43 | `OPEN` | `consumer-migration` | `lex/prototype/src/**`, `lex/research/provincetown/**`, `lex/jurisdictions/provincetown/**` |
| #44 | `OPEN` | `consumer-migration` | `design-system/workshop.js`, `design-system/bundle.py`, `design-system/tests/workshop.py`, `design-system/fixtures/**` |
| #45 | `OPEN` | `consumer-migration` | `GIS export recipes for parcels and property points`, `Google Earth parcel outputs only` |
| #46 | `OPEN` | `consumer-migration` | `macmillan/src/ui/world.ts`, `macmillan/src/ui/approachLoader.ts`, `macmillan/pipeline/earth.py`, `macmillan/scripts/build_approach_imagery.mjs` |
| #47 | `OPEN` | `consumer-migration` | `GIS bathymetry preparation recipe`, `staged bathymetry package only` |
| #48 | `OPEN` | `consumer-migration` | `macmillan/pipeline/build_terrain.py`, `macmillan/src/town/terrain.ts`, `macmillan/src/town/coastalStructures.ts`, `macmillan/src/town/progressiveLod.ts` |
| #49 | `OPEN` | `consumer-migration` | `GIS survey target review and sidescan-specific export recipes only` |
| #50 | `OPEN` | `consumer-migration` | `macmillan/pipeline/build_buildings_roads.py`, `macmillan/src/town/buildings.ts`, `macmillan/src/town/landmarks.ts`, `macmillan/src/town/roadsAndCanopy.ts`, `macmillan/src/ui/search.ts`, `macmillan/src/sim/routing.ts`, `macmillan/src/sim/solarAnalysis.ts`, `macmillan/src/sim/viewshed.ts` |
| #51 | `OPEN` | `consumer-migration` | `GIS habitat and reference-layer export recipes only` |
| #52 | `OPEN` | `consumer-migration` | `macmillan/pipeline/build_flood_layers.py`, `macmillan/src/sim/floodEngine.ts`, `macmillan/src/sim/exposure.ts`, `macmillan/src/sim/scenarios.ts`, `macmillan/src/sim/stormExercise.ts`, `macmillan/src/ui/floodComparison.ts`, `macmillan/src/ui/impactScorecard.ts` |
| #53 | `OPEN` | `consumer-migration` | `macmillan/pipeline/build_marine_layers.py`, `macmillan/src/sim/marineOps.ts` |
| #54 | `CLOSED` | `deferred-no-writes` | *(none — deferred)* |
| #55 | `OPEN` | `consumer-migration` | `macmillan/src/env/environment.ts`, `macmillan/src/env/observations.ts`, `macmillan/scripts/verify_observations.mjs` |
| #56 | `OPEN` | `consumer-migration` | `pierkeeper/scripts/chart/**`, `pierkeeper/backend/internal/api/chart_tiles.go`, `pierkeeper/web/src/map/basemap.ts` |
| #57 | `OPEN` | `consumer-migration` | `Copy of the marina reconstruction QGIS project and its layout-specific exports only` |
| #58 | `OPEN` | `consumer-migration` | `macmillan/pipeline/build_replay.mjs`, `macmillan/pipeline/fetch_replay.sh`, `macmillan/src/sim/harborReplay.ts`, `macmillan/src/sim/daySamples.ts`, `macmillan/src/ui/shoreline.ts` |
| #59 | `CLOSED` | `deferred-no-writes` | *(none — deferred)* |
| #60 | `OPEN` | `consumer-migration` | `Staged copy of the principal QGIS project and its print layouts only` |
| #61 | `OPEN` | `consumer-migration` | `pierkeeper/scripts/towns/**`, `pierkeeper/backend/internal/towns/**`, `pierkeeper/web/src/map/useTowns.ts`, `pierkeeper/web/src/map/useRegionTowns.ts`, `pierkeeper/web/src/tideline/TownSheet.tsx`, `pierkeeper/backend/internal/authorityfacts/public.go` |
| #62 | `OPEN` | `consumer-migration` | `macmillan/pipeline/extract_pier_fixture.py`, `macmillan/pipeline/export_pier_gis_ref.py`, `macmillan/src/pier/**`, `macmillan/src/sim/pierInfra.ts`, `macmillan/src/sim/townXray.ts`, `macmillan/gis/qgis/**`, `macmillan/src/ui/section.ts`, `macmillan/src/ui/profile.ts` |
| #63 | `OPEN` | `consumer-migration` | `pierkeeper/backend/internal/ingest/**`, `pierkeeper/backend/internal/raster/**`, `pierkeeper/backend/internal/spatial/{depthrender,sonar,survey_layer}.go`, `pierkeeper/web/src/map/DepthOverlays.tsx`, `pierkeeper/web/src/map/useDepthProbe.ts` |
| #64 | `OPEN` | `consumer-migration` | `macmillan/relay/**`, `macmillan/src/sim/liveInfraAdapter.ts`, `macmillan/src/sim/infraAlerts.ts`, `macmillan/src/ui/alertsHud.ts`, `macmillan/pilot/**` |
| #65 | `OPEN` | `consumer-migration` | `pierkeeper/backend/internal/inventory/**`, `pierkeeper/backend/internal/spatial/{feed,structures,geojson,visibility,patons}.go`, `pierkeeper/web/src/inventory/**`, `pierkeeper/web/src/map/{usePlaces,useTownLayers,harborLayers}.ts` |
| #66 | `OPEN` | `consumer-migration` | `macmillan/src/ui/waterfrontMap.ts`, `macmillan/src/ui/meetingPack.ts`, `macmillan/src/ui/roiExport.ts`, `macmillan/src/ui/boardMode.ts`, `macmillan/src/ui/share.ts`, `macmillan/build/build_digital_twin.py` |
| #67 | `OPEN` | `consumer-migration` | `pierkeeper/backend/internal/permits/**`, `pierkeeper/backend/internal/vessels/catalog.go`, `pierkeeper/backend/internal/vessels/seed.go`, `pierkeeper/web/src/permitform/**`, `pierkeeper/web/src/pages/{Available,PublicWaitlist}.tsx` |
| #68 | `OPEN` | `integration-owner-macmillan` | `macmillan/src/main.ts`, `macmillan/src/core/**`, `macmillan/src/ui/controls.ts`, `macmillan/public/data/**`, `macmillan/package.json`, `macmillan/package-lock.json`, `macmillan/vite.config.*`, `macmillan/tsconfig.json`, `macmillan/index.html`, `macmillan/.github/workflows/**` |
| #69 | `OPEN` | `integration-owner-pierkeeper` | `pierkeeper/openapi/**`, `pierkeeper/packages/core/**`, `pierkeeper/backend/internal/api/router.go`, `pierkeeper/backend/internal/api/gen.go`, `pierkeeper/web/src/map/MapFrame.tsx`, `pierkeeper/Makefile`, `pierkeeper/package.json`, `pierkeeper/go.mod`, `pierkeeper/go.sum`, `pierkeeper/.github/workflows/**`, `pierkeeper/railway.*`, `pierkeeper/Dockerfile*` |
| #70 | `OPEN` | `integration-owner-embeds` | `tools/index.html`, `tools/docs/embed-views.md`, `tools/.github/workflows/**`, `department-managed-embed-config` |
| #71 | `OPEN` | `migration-closeout-owner` | `data-catalog/migrations/v2/results/**`, `data-catalog/docs/migration-report.md`, `data-catalog/README.md` |
| #113 | `OPEN` | `catalog-browser-owner` | `data-catalog/browser/**`, `data-catalog/scripts/health/**`, `data-catalog/tests/browser/**`, `data-catalog/.github/workflows/catalog-health.yml` |
