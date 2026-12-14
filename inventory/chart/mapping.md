# PierKeeper `chart` Basemap & Nautical Chart Mapping (`#31`)

Inspected revisions in `Town-of-Provincetown/pierkeeper`:
- `origin/prod`: `92738430878bd96e5052392cf13cedeaf1cc8cb3`
- `origin/staging`: `2a7569be21b5dec5fd4504f2341f9935dd10979c`

## Products Owned

1. `basemap.street` (`2026-12-14.1`, `service`):
   - Primary street raster source: OpenStreetMap (`https://tile.openstreetmap.org/{z}/{x}/{y}.png`, `tileSize: 256`, `maxzoom: 19`, `© OpenStreetMap contributors`). Browser sends standard `User-Agent`/`Referer` headers (verified in `docs/security/201-cmr-17-assessment.md`).
   - Satellite raster source & fallback: Esri World Imagery (`https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/{z}/{y}/{x}`, `tileSize: 256`, `maxzoom: 19`, `Imagery © Esri`). Not mirrored or cached on PierKeeper servers.
2. `basemap.nautical` (`2026-12-14.1`, `reference`):
   - Built by `scripts/chart/build.sh` over New England bounding box `[-74.0, 40.5, -66.5, 47.6]`:
     - `protomaps-new-england.pmtiles`: extracted from `build.protomaps.com` up to `maxzoom=14` (`earth`, `water`, `places` vector layers).
     - `shoals-new-england.pmtiles`: dissolved NOAA S-57 ENC `DEPARE` polygons where `DRVAL2 <= 5.5` m from `ME_ENCs.zip`, `NH_ENCs.zip`, `MA_ENCs.zip`, `RI_ENCs.zip`, `CT_ENCs.zip` (`z0-z14` on `prod`; `z0-z9` on `staging`).
     - `noaa-enc-new-england.pmtiles` (`staging` only): `z10-z14` detail layers `depare` (`z10+`), `depcnt` (`z12+`), `soundg` (`z14+`), `sbdare` (`z14+`), `drgare` (`z10+`), `sndwav` (`z12+`) clipped with `US6 > US5 > US4` scale-band priority (`ST_Difference` mask on `M_COVR CATCOV=1` / `DEPARE` footprints), stripping Z coordinates and retaining `DRVAL1`, `DRVAL2`, `VALDCO`, `VALSOU`, `NATSUR`, `OBJNAM` (depths in meters below MLLW, displayed in `ft` via `3.28084` or `m` via `applyChartDepthUnit`).
   - Served by `backend/internal/api/chart_tiles.go` on `GET /tiles/{file}` and `HEAD /tiles/{file}` (`application/vnd.pmtiles`, `Accept-Ranges: bytes`, `Cache-Control: public, max-age=86400`, allowlisted filenames only).
   - Browser fallback (`web/src/map/basemap.ts:probeChartTiles`): runs `HEAD /tiles/protomaps-new-england.pmtiles`; on non-OK status or network error, enables the Esri `satellite` layer while keeping the Nautical chart option selected.

## Rights, Attribution & Non-Navigation Warning

- NOAA ENC attribution `"NOAA ENC (not for navigation)"` is preserved on all chart layers; PierKeeper is not an official ECDIS or navigation system.
- Upstream historical chart archive `chart.archive` (`#16`) and `imagery.satellite` (`#21`) are tracked as upstream reads in `dependencies.json` without redistributing Esri or unverified third-party imagery bytes.
