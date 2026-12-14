# MacMillan 2D Map, Offline Pack & Exports (`pack`, #30)

- **Inspected revisions**:
  - `Town-of-Provincetown/macmillan@origin/prod` (`ce8cd11f2c808cd21b86dc03d2a6b828a6fbebf0`): `src/ui/{waterfrontMap,meetingPack,meeting,roiExport,boardMode,presentation,share}.ts`, `src/core/viewState.ts`, `public/meeting-sw.js`, `vite.config.ts`, `.github/workflows/{deploy-pages,publish-prod}.yml`, `build/build_digital_twin.py`, `docs/{meeting,release}.md`, `scripts/verify_meeting.py`
  - `Town-of-Provincetown/macmillan@origin/main` (`501ac42a85657de0b0e541d6511b099fa470f9f4`): note `origin/main` removed `__PUBLIC_DATASET__` digest in `vite.config.ts`, `viewDatasetChanged()` check and `#map-structure` multi-building parcel selector in `waterfrontMap.ts`, and SHA-256 cached body verification in `meetingPack.ts:complete()`; `origin/prod` (`ce8cd11`) is the authoritative production baseline.

## Owned Products

| Catalog ID | Edition | Role / Kind | Scope |
| --- | --- | --- | --- |
| `views.waterfront` | `2026-12-14.1` | `reference` (`approved`) | Secondary 2D map loader (`waterfrontMap.ts`), board/presentation modes (`boardMode.ts`, `presentation.ts`), public `?view=` link schema (`viewState.ts`, `share.ts`), GLB/OBJ ROI exports (`roiExport.ts`), and legacy build inventory. |
| `views.meeting-pack` | `2026-12-14.1` | `file` (`approved`, `data/meeting_pack_assets.csv`) | Verified offline meeting pack allowlist (`125` data files totaling `10,521,849` bytes from `vite.config.ts:meetingLayers()`), SHA-256 manifest digest reconciliation, and `meeting-sw.js` caching/permission rules. |

## Manifest Digest Reconciliation (`macmillan@origin/prod`)
1. **`__PUBLIC_DATASET__` (`b18a6ab4c4eb`)**:
   Computed in `vite.config.ts` as the first 12 hex chars of `SHA-256` over the concatenated SHA-256 hex digests of 5 core manifests:
   - `buildings/manifest.json`: `d1db312a1978dec35c68aca13a5d1ca602eeefc455fd8d108f27eac82d423187` (`2,525` B)
   - `flood/manifest.json`: `e77390b9a1f08e7ea93c8abf2bcc69328bd528d946be8982c51576b8100b36e3` (`26,094` B)
   - `pier/macmillan_pier.json`: `ab181ddf5d4d54c43823808cd84eaf7e82397792ef5882744efbc83cd234bdc1` (`276,798` B)
   - `replay/manifest.json`: `7a492cf49e0d873284724c115c49eca85a4368333c8479ddc2443573bbb79603` (`439` B)
   - `terrain/manifest.json`: `94305743ab5212ce5a6c99acea4943dc6998854057040911d46bfa2967d7f5fb` (`15,695` B)
   Used by `viewState.ts:viewDatasetChanged()` to warn when a shared `?view=` URL was created against a different dataset build.
2. **Offline Meeting Pack (`meeting.json` & `meeting-sw.js`)**:
   - `vite.config.ts:meetingLayers()` selects `125` public data files (`10,521,849` B) plus `index.html` and Vite `assets/*` chunks.
   - `pack.version = sha256(JSON.stringify(files)).slice(0, 12)`; `pack.bytes = sum(file.bytes)`.
   - `meetingPack.ts` requires `1.1x` free storage quota, checks `sha256` and `byteLength` on download AND in `complete()` on cached bodies, uses `navigator.locks` single-writer locking, and commits `meeting-active` atomically.
   - `meeting-sw.js` never caches `POST`/`PATCH`, `authorization` requests, `cache: "no-store"`, third-party origins, or query-string data paths.

## Legacy / Retired Builds & Exports
- **Legacy single-file build**: `build/build_digital_twin.py` + `build/viewer_template.html` + `MacMillan_Pier_3D_Model.obj` (retained historical artifacts; superseded by Vite `dist/` deployed via `.github/workflows/deploy-pages.yml` from `refs/heads/prod`).
- **Retired guided arrival**: Original arrival tour retired in commit `2712532` in favor of the globe-to-pier entry (`docs/release.md`).
- **Offline asset catalog split (`world` #21)**:
  - `imagery.satellite`: `23` bundled NASA Blue Marble files (`data/earth/{0..2}-{x}-{y}.jpg` [21], `cape.jpg`, `northeast.jpg`).
  - `imagery.aerial`: `10` approach files (`data/earth/approach/manifest.json` + `9` feathered `.webp` tiles).
- **2D fallback & ROI export**:
  - `waterfrontMap.ts` loads `pier`, `roads`, `flood/asset_exposure.json`, `flood/manifest.json`, `flood/dem_{town,core}.bin`, `buildings/{manifest,search_index,<districts>}.json`, and `pier/infra_{points,lines}.geojson`; maps multi-structure parcels via `#map-structure`.
  - `roiExport.ts` exports visible 3D scene meshes (`pier`, `waterfront`, `peninsula`) to client-local `.glb` / `.obj` tagged with `EPSG:2249` (`E0, N0`, `NAVD88`, `US_survey_feet`), never writing back to the catalog.
  - Note on `pier/infra_*.geojson` and `macmillan_pier.json` in `meetingLayers()`: the upstream `macmillan` bundle currently includes those files directly; `data-catalog` V1 flags licensee names in `westFloats`, private `mac16`, and operational `infra_*.geojson` utility coordinates under `#28` (`pier`) so V2 migration (`#66`, `#68`) can switch the pack allowlist to cleared public editions.
