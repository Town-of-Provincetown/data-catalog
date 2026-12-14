# PierKeeper `surveys` Ingest, Raster & Depth Tile Mapping (`#33`)

Inspected revisions in `Town-of-Provincetown/pierkeeper`:
- `origin/prod`: `92738430878bd96e5052392cf13cedeaf1cc8cb3`
- `origin/staging`: `2a7569be21b5dec5fd4504f2341f9935dd10979c`

## Survey Pipelines

1. **Bathymetry GeoTIFF (`depth_raster`)**:
   - Handler: `backend/internal/api/depth_handlers.go` (`POST /api/v1/admin/depth-survey`, 256 MiB cap, `RequireAdmin`), `backend/internal/spatial/service.go:IngestDepthSurvey`.
   - CRS & Datum: Validates `SourceSrid != 0` and `sridIsMetric` (rejects geographic CRSs such as `EPSG:4326` with `ErrBadSurvey` -> 400). Computes `depth_m = lowWaterOffsetM - elev_m`; `minDepth = lowWaterOffsetM - MaxElev`, `maxDepth = lowWaterOffsetM - MinElev`.
   - Probe: `GET /api/v1/map/depth-at?lng=&lat=` (`DepthAtPoint`) returns depth below MLLW in meters, or `null` when off-coverage / nodata / no survey.
   - Tiles: `GET /api/v1/map/depth-tiles/{z}/{x}/{y}` (`depth_tiles_handler.go`, `RenderDepthTile`, `depthrender.go`): PostGIS resamples to a 264x264 `EPSG:3857` grid with 4-pixel hillshade buffer; Go `compositeDepthTile` crops 256x256 PNG. Cells `<= -100000.0` (sentinel `-999999.0`) are transparent nodata; cells with `depth <= 0` render drying/intertidal crosshatch; off-coverage tiles return `204 No Content`. Per-tenant LRU tile cache is cleared on upload/delete/restore (`staging` adds archive/restore).
2. **Side-scan Sonar GeoTIFF (`sonar_raster`)**:
   - Handlers: `backend/internal/api/sonar_handlers.go`, `backend/internal/ingest/service.go`, `backend/internal/ingest/sonar.go`, `backend/internal/raster/gdal.go`.
   - Streams up to 512 MiB upload to object staging, runs async windowed GDAL (`gdalinfo -json`, `gdal_translate -srcwin`, `Downsample` overview pyramid) requiring a projected metric CRS, and serves `GET /api/v1/map/sonar-tiles/{z}/{x}/{y}` under tenant RLS.
3. **Vector Survey Display Layers (`eelgrass`, `mooring_block`)**:
   - Handlers: `backend/internal/api/survey_layer_handlers.go`, `backend/internal/spatial/survey_layer.go`.
   - Reprojects incoming GeoJSON FeatureCollections from native CRS to `EPSG:4326` in PostGIS; display-only (`staging` adds soft-delete/archive/restore).

## Tenant & Role Isolation

- Mutations (`POST`, `DELETE`, archive/restore) require tenant admin authentication + CSRF (`RequireAdmin`).
- Tenant isolation is enforced via `tenancy.RequireTenant` and PostgreSQL Row-Level Security (`WithTenantTx` / `WithTenantTxRaw`).
- No uploaded tenant survey files or object storage keys are stored in `data-catalog`.
