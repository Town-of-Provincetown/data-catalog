# Tool inventory and issue map

This is the initial survey of existing consumers and their data dependencies, dated **December 14, 2026**. It gives each tool or independently maintained part of a tool its own assignment. [The coverage audit](coverage.md) (`#2`) reconciles it with actual deployments, other town systems, the staff register, and supplementary GIS holdings, and [the GIS register reconciliation](gis-register.md) (`#3`) reconciles all 33 staff register entries.

> **V1 Release Status (`v1.0.0` Release Candidate, `2026-12-14.1`):** All **30** consumer surveys (`80` catalog records across `79` logical IDs: `67` `approved`, `11` `candidate`, `2` `excluded`, `1` `supersedes` edge) and all **33** staff GIS register rows (`24` `candidate`, `9` `excluded`) are reconciled with `missing: []` and `unexpected: []` in [the coverage ledger](coverage.md) and [the edition reconciliation report](../reports/reconciliation/v1-reconciliation.md). The deterministic release bundle is staged in [`releases/v1/`](../releases/v1/RELEASE_NOTES.md) ([`manifest.json`](../releases/v1/manifest.json), [`checksums.sha256`](../releases/v1/checksums.sha256)) for PR merge, tag `v1.0.0`, and V2 pinning ([`#38`](https://github.com/Town-of-Provincetown/data-catalog/issues/38)). Note on GIS row counts below: `#3` reconciled `gis-reg-17` (*LynxLog property points*) from `parcels` (`7` -> **6 rows**) to `mooring` (`6` -> **7 rows**).

**How to use this page.** Follow the V1 link to trace, standardize and publish the approved inputs for a tool. Follow V2 only after release. The key identifies `inventory/<key>/` and `products/<key>/` in V1. Each V2 issue names its own writable files or project copy. [Read the publication and migration guide](plan.md).

## V1 closeout

The [v1.0.0 release](https://github.com/Town-of-Provincetown/data-catalog/releases/tag/v1.0.0) preserves the 30 original surveys. The following owner decisions supersede the corresponding pending requests in the historical reports. Apply them to the V2 baseline and completion review. Do not recreate deferred tickets from the historical inventory.

| Assignment | Current scope |
| --- | --- |
| [Bathymetry](../inventory/bathy/README.md) | Only the original CCS 50 cm raster is authoritative and cleared for public redistribution. Retain the April working copy as a restricted display derivative. Use the source fingerprint when obtaining the raster. The published release contains the reference, not a raster download. |
| Moorings and Chapter 91 | Both surveys and their migrations are deferred. Preserve existing evidence without changing projects or publishing additional records. |
| [Main QGIS project](../inventory/qgis/README.md) | Preserve the three retired QField links and temporary layer untouched. With ten mooring rows also deferred, 41 of 55 rows remain in scope, including the group container. |

The original issue map below records the surveys as inspected. The [V2 baseline](https://github.com/Town-of-Provincetown/data-catalog/issues/38) must carry the exceptions forward. Separate V2 review items for infrastructure access, staging authority and legal identifiers remain in the release notes.

## Survey evidence

| Area | What was inspected | Coverage question |
| --- | --- | --- |
| Harbor tools | [Pages source](https://github.com/Town-of-Provincetown/tools/tree/bc2b4399f5ee4a7139dc5f29bbe0094745b412d3) | The root index lists Water Level. The tree also contains Wind & Tide, Bid Manager and the Lean research pilot. Check direct URLs, legacy links and embedded views separately. |
| MacMillan | [Town digital twin](https://github.com/Town-of-Provincetown/macmillan/tree/ce8cd11f2c808cd21b86dc03d2a6b828a6fbebf0) | Trace the data builders, 3D and 2D readers, GIS registry, optional status service, history, export paths and offline packaging. A derived grid or scene is not the original survey. |
| PierKeeper | [Production source](https://github.com/Town-of-Provincetown/pierkeeper/tree/92738430878bd96e5052392cf13cedeaf1cc8cb3) and [staging source](https://github.com/Town-of-Provincetown/pierkeeper/tree/2a7569be21b5dec5fd4504f2341f9935dd10979c) | Keep staging-only authority research and field layers distinct from live capabilities. Public map inputs and private tenant records have different owners. |
| Lex | [Research register](https://github.com/Town-of-Provincetown/lex/tree/ad64a35cf85c191b7bbd2e48d2b08c62689c69c5), [reader source](https://github.com/Town-of-Provincetown/lex/tree/6dcd97d141f1a13306c310ec3d6cdc3915e24518) and [Pages artifacts](https://github.com/Town-of-Provincetown/lex/tree/4ec9e3ee0746a7d66b94711aa76932eaa7b122f5) | Confirm which branch builds the reader and reconcile its source editions with the Lean archive. |
| Design system | [Workshop](https://github.com/Town-of-Provincetown/design-system/tree/a4dd5acb827db218912da8bbe1a15337b9a5d136) | Keep examples offline and visibly illustrative. Design assets and personal preferences are outside the shared data products. |
| GIS and map workflows | Staff register and project metadata | Inventory originals, working layers, QGIS, retired field copies, exports and other referenced folders. Validate holdings and rights in authorized storage. |

## GIS baseline

The staff register lists **33 records** across 14 source entries, 9 working entries, 3 project entries, 1 field package, 2 exports and 4 entries in other folders. It records 28 current, 2 awaiting review and 3 superseded. These are counts of register rows, not counts of distinct files, licenses or active datasets. Reconcile the current register again before release.

The survey owners below are responsible for different groups of records. One row can describe several projects or outputs. Each owner should enumerate them separately, identify the current edition and link dependent tools. The staff crosswalk stays outside the public repository. No superseded package is scheduled for reactivation.


### GIS projects, sources and exports

| Consumer or workflow | Key | Input family | Rows | V1 | V2 |
| --- | --- | --- | ---: | --- | --- |
| Property layers and Google Earth exports | `parcels` | Parcel editions, joins and KML/KMZ derivatives | 7 | [#13](https://github.com/Town-of-Provincetown/data-catalog/issues/13) | [#45](https://github.com/Town-of-Provincetown/data-catalog/issues/45) |
| Harbor survey and bathymetry processing | `bathy` | The survey delivery and depth grid variants | 3 | [#14](https://github.com/Town-of-Provincetown/data-catalog/issues/14) | [#47](https://github.com/Town-of-Provincetown/data-catalog/issues/47) |
| Sidescan and target review | `sonar` | Sonar mosaics, lines and target revisions | 4 | [#15](https://github.com/Town-of-Provincetown/data-catalog/issues/15) | [#49](https://github.com/Town-of-Provincetown/data-catalog/issues/49) |
| Habitat, boundaries and chart references | `habitat` | Ecology, boundary and historical chart editions | 5 | [#16](https://github.com/Town-of-Provincetown/data-catalog/issues/16) | [#51](https://github.com/Town-of-Provincetown/data-catalog/issues/51) |
| Mooring review and field design projects (deferred) | `mooring` | Mooring evidence and design layers | 6 | [#17](https://github.com/Town-of-Provincetown/data-catalog/issues/17) | [#54](https://github.com/Town-of-Provincetown/data-catalog/issues/54) |
| Marina reconstruction and float layouts | `marina` | Historical reconstructions and measured layouts | 4 | [#18](https://github.com/Town-of-Provincetown/data-catalog/issues/18) | [#57](https://github.com/Town-of-Provincetown/data-catalog/issues/57) |
| Chapter 91 waterfront access (deferred) | `access` | Historical lines and access references | 1 | [#19](https://github.com/Town-of-Provincetown/data-catalog/issues/19) | [#59](https://github.com/Town-of-Provincetown/data-catalog/issues/59) |
| Main QGIS project and field archive | `qgis` | Project dependencies and archive status | 3 | [#20](https://github.com/Town-of-Provincetown/data-catalog/issues/20) | [#60](https://github.com/Town-of-Provincetown/data-catalog/issues/60) |

### Harbor tools, embeds and civic applications

| Consumer or workflow | Key | Input family | V1 | V2 |
| --- | --- | --- | --- | --- |
| [Water Level](https://github.com/Town-of-Provincetown/tools/blob/bc2b4399f5ee4a7139dc5f29bbe0094745b412d3/water-level/index.html) | `water` | NOAA gauge observations, forecasts, flood categories and astronomical tides | [#6](https://github.com/Town-of-Provincetown/data-catalog/issues/6) | [#39](https://github.com/Town-of-Provincetown/data-catalog/issues/39) |
| [Wind & Tide](https://github.com/Town-of-Provincetown/tools/blob/bc2b4399f5ee4a7139dc5f29bbe0094745b412d3/wind-and-tide/index.html) | `wind` | Embedded map layers and simulated model series | [#7](https://github.com/Town-of-Provincetown/data-catalog/issues/7) | [#40](https://github.com/Town-of-Provincetown/data-catalog/issues/40) |
| [Bid Manager](https://github.com/Town-of-Provincetown/tools/tree/bc2b4399f5ee4a7139dc5f29bbe0094745b412d3/bid-manager/src/api) | `bid` | Procurement reference fields and demonstration fixtures | [#8](https://github.com/Town-of-Provincetown/data-catalog/issues/8) | [#41](https://github.com/Town-of-Provincetown/data-catalog/issues/41) |
| [Lex Lean shellfish pilot](https://github.com/Town-of-Provincetown/tools/tree/bc2b4399f5ee4a7139dc5f29bbe0094745b412d3/lex-lean) | `lean` | Pinned law sources and verification cases | [#9](https://github.com/Town-of-Provincetown/data-catalog/issues/9) | [#42](https://github.com/Town-of-Provincetown/data-catalog/issues/42) |
| [Lex municipal code reader](https://github.com/Town-of-Provincetown/lex/blob/6dcd97d141f1a13306c310ec3d6cdc3915e24518/prototype/src/import.py) | `lex` | Reader editions, structures and citation links | [#10](https://github.com/Town-of-Provincetown/data-catalog/issues/10) | [#43](https://github.com/Town-of-Provincetown/data-catalog/issues/43) |
| [Design system workshop](https://github.com/Town-of-Provincetown/design-system/blob/a4dd5acb827db218912da8bbe1a15337b9a5d136/workshop.js) | `design` | Illustrative water, map and permit data | [#11](https://github.com/Town-of-Provincetown/data-catalog/issues/11) | [#44](https://github.com/Town-of-Provincetown/data-catalog/issues/44) |
| [Harbor Tools index and embedded views](https://github.com/Town-of-Provincetown/tools/blob/bc2b4399f5ee4a7139dc5f29bbe0094745b412d3/index.html) | `embeds` | Public launch URLs, embed settings and third-party dependencies | [#12](https://github.com/Town-of-Provincetown/data-catalog/issues/12) | [#70](https://github.com/Town-of-Provincetown/data-catalog/issues/70) |

### MacMillan

| Consumer or workflow | Key | Input family | V1 | V2 |
| --- | --- | --- | --- | --- |
| [MacMillan globe and approach imagery](https://github.com/Town-of-Provincetown/macmillan/blob/ce8cd11f2c808cd21b86dc03d2a6b828a6fbebf0/src/ui/world.ts) | `world` | Global basemaps and aerial tiles | [#21](https://github.com/Town-of-Provincetown/data-catalog/issues/21) | [#46](https://github.com/Town-of-Provincetown/data-catalog/issues/46) |
| [MacMillan terrain and coastal structures](https://github.com/Town-of-Provincetown/macmillan/blob/ce8cd11f2c808cd21b86dc03d2a6b828a6fbebf0/pipeline/build_terrain.py) | `terrain` | Land elevation, topobathymetry and coastal structures | [#22](https://github.com/Town-of-Provincetown/data-catalog/issues/22) | [#48](https://github.com/Town-of-Provincetown/data-catalog/issues/48) |
| [MacMillan buildings, roads and planning tools](https://github.com/Town-of-Provincetown/macmillan/blob/ce8cd11f2c808cd21b86dc03d2a6b828a6fbebf0/pipeline/build_buildings_roads.py) | `built` | Footprints, parcel relationships, streets, canopy and search | [#23](https://github.com/Town-of-Provincetown/data-catalog/issues/23) | [#50](https://github.com/Town-of-Provincetown/data-catalog/issues/50) |
| [MacMillan flood comparison and exposure](https://github.com/Town-of-Provincetown/macmillan/blob/ce8cd11f2c808cd21b86dc03d2a6b828a6fbebf0/pipeline/build_flood_layers.py) | `flood` | Connected water, flood scenarios and exposure outputs | [#24](https://github.com/Town-of-Provincetown/data-catalog/issues/24) | [#52](https://github.com/Town-of-Provincetown/data-catalog/issues/52) |
| [MacMillan marine operations](https://github.com/Town-of-Provincetown/macmillan/blob/ce8cd11f2c808cd21b86dc03d2a6b828a6fbebf0/pipeline/build_marine_layers.py) | `marine` | Harbor depth, navigation and eelgrass layers | [#25](https://github.com/Town-of-Provincetown/data-catalog/issues/25) | [#53](https://github.com/Town-of-Provincetown/data-catalog/issues/53) |
| [MacMillan live conditions](https://github.com/Town-of-Provincetown/macmillan/blob/ce8cd11f2c808cd21b86dc03d2a6b828a6fbebf0/src/env/environment.ts) | `weather` | Weather, wind and wave providers | [#26](https://github.com/Town-of-Provincetown/data-catalog/issues/26) | [#55](https://github.com/Town-of-Provincetown/data-catalog/issues/55) |
| [MacMillan harbor history and shoreline](https://github.com/Town-of-Provincetown/macmillan/blob/ce8cd11f2c808cd21b86dc03d2a6b828a6fbebf0/pipeline/build_replay.mjs) | `replay` | Dated shoreline evidence and harbor-day playback | [#27](https://github.com/Town-of-Provincetown/data-catalog/issues/27) | [#58](https://github.com/Town-of-Provincetown/data-catalog/issues/58) |
| [MacMillan pier inspection and GIS registry](https://github.com/Town-of-Provincetown/macmillan/tree/ce8cd11f2c808cd21b86dc03d2a6b828a6fbebf0/public/data/pier) | `pier` | Pier geometry, infrastructure IDs and engineering views | [#28](https://github.com/Town-of-Provincetown/data-catalog/issues/28) | [#62](https://github.com/Town-of-Provincetown/data-catalog/issues/62) |
| [MacMillan telemetry and live status](https://github.com/Town-of-Provincetown/macmillan/blob/ce8cd11f2c808cd21b86dc03d2a6b828a6fbebf0/relay/README.md) | `relay` | Status semantics and live GIS feed contracts | [#29](https://github.com/Town-of-Provincetown/data-catalog/issues/29) | [#64](https://github.com/Town-of-Provincetown/data-catalog/issues/64) |
| [MacMillan 2D map, offline pack and exports](https://github.com/Town-of-Provincetown/macmillan/blob/ce8cd11f2c808cd21b86dc03d2a6b828a6fbebf0/src/ui/waterfrontMap.ts) | `pack` | Secondary loaders, meeting assets and export dependencies | [#30](https://github.com/Town-of-Provincetown/data-catalog/issues/30) | [#66](https://github.com/Town-of-Provincetown/data-catalog/issues/66) |

### PierKeeper

| Consumer or workflow | Key | Input family | V1 | V2 |
| --- | --- | --- | --- | --- |
| [PierKeeper Tideline basemap](https://github.com/Town-of-Provincetown/pierkeeper/blob/92738430878bd96e5052392cf13cedeaf1cc8cb3/scripts/chart/build.sh) | `chart` | Street, satellite, chart tiles and fallback sources | [#31](https://github.com/Town-of-Provincetown/data-catalog/issues/31) | [#56](https://github.com/Town-of-Provincetown/data-catalog/issues/56) |
| [PierKeeper town directory and authority views](https://github.com/Town-of-Provincetown/pierkeeper/blob/92738430878bd96e5052392cf13cedeaf1cc8cb3/scripts/towns/build.sh) | `towns` | Municipal boundaries and approved town facts | [#32](https://github.com/Town-of-Provincetown/data-catalog/issues/32) | [#61](https://github.com/Town-of-Provincetown/data-catalog/issues/61) |
| [PierKeeper survey import and depth overlays](https://github.com/Town-of-Provincetown/pierkeeper/tree/92738430878bd96e5052392cf13cedeaf1cc8cb3/backend/internal/ingest) | `surveys` | Survey formats, sonar, rasters and depth tiles | [#33](https://github.com/Town-of-Provincetown/data-catalog/issues/33) | [#63](https://github.com/Town-of-Provincetown/data-catalog/issues/63) |
| [PierKeeper harbor map and inventory](https://github.com/Town-of-Provincetown/pierkeeper/tree/92738430878bd96e5052392cf13cedeaf1cc8cb3/web/src/inventory) | `inventory` | Places, asset geometry, public layers and inventory imports | [#34](https://github.com/Town-of-Provincetown/data-catalog/issues/34) | [#65](https://github.com/Town-of-Provincetown/data-catalog/issues/65) |
| [PierKeeper permits, vessels and service workflows](https://github.com/Town-of-Provincetown/pierkeeper/tree/92738430878bd96e5052392cf13cedeaf1cc8cb3/backend/internal/permits) | `permits` | Shared service lists and operational data boundaries | [#35](https://github.com/Town-of-Provincetown/data-catalog/issues/35) | [#67](https://github.com/Town-of-Provincetown/data-catalog/issues/67) |

## Shared responsibilities

| Sequence | Owner and evidence |
| --- | --- |
| V1 · Start together | [#1](https://github.com/Town-of-Provincetown/data-catalog/issues/1) sets records and IDs. [#2](https://github.com/Town-of-Provincetown/data-catalog/issues/2) checks all consumers and owns new discoveries. [#3](https://github.com/Town-of-Provincetown/data-catalog/issues/3) reconciles the staff GIS register. |
| V1 · Test while surveying | [#4](https://github.com/Town-of-Provincetown/data-catalog/issues/4) builds the validator and index generator. [#5](https://github.com/Town-of-Provincetown/data-catalog/issues/5) checks coordinates, datums, units and time. |
| V1 · Finish | [#36](https://github.com/Town-of-Provincetown/data-catalog/issues/36) resolves overlapping editions. [#37](https://github.com/Town-of-Provincetown/data-catalog/issues/37) publishes the verified v1.0.0 release after every survey and coverage check. |
| V2 · Pin first | [#38](https://github.com/Town-of-Provincetown/data-catalog/issues/38) freezes the release, baseline fixtures and consumer boundaries. Then start independent V2 issues from the tables. |
| V2 · Integrate | [#68](https://github.com/Town-of-Provincetown/data-catalog/issues/68) owns the MacMillan shared build. [#69](https://github.com/Town-of-Provincetown/data-catalog/issues/69) owns PierKeeper shared API and generated clients. [#70](https://github.com/Town-of-Provincetown/data-catalog/issues/70) verifies links and embeds after their targets. |
| V2 · Close | [#71](https://github.com/Town-of-Provincetown/data-catalog/issues/71) reconciles every migration and publishes the coverage report. |

## Dependencies to check first

- **Water.** [#6](https://github.com/Town-of-Provincetown/data-catalog/issues/6) defines the NOAA station products reused by [#26](https://github.com/Town-of-Provincetown/data-catalog/issues/26). [#7](https://github.com/Town-of-Provincetown/data-catalog/issues/7) keeps demonstration data separate.
- **Land and water.** [#14](https://github.com/Town-of-Provincetown/data-catalog/issues/14) establishes which survey edition feeds [#22](https://github.com/Town-of-Provincetown/data-catalog/issues/22). [#24](https://github.com/Town-of-Provincetown/data-catalog/issues/24) and [#25](https://github.com/Town-of-Provincetown/data-catalog/issues/25) report different derivatives. Reference the appropriate grid in each view.
- **Property.** [#13](https://github.com/Town-of-Provincetown/data-catalog/issues/13) defines parcel editions. [#23](https://github.com/Town-of-Provincetown/data-catalog/issues/23) owns the structures and roads consumed by [#7](https://github.com/Town-of-Provincetown/data-catalog/issues/7) and [#30](https://github.com/Town-of-Provincetown/data-catalog/issues/30). Avoid joining on street address alone.
- **Law.** [#9](https://github.com/Town-of-Provincetown/data-catalog/issues/9) owns source editions used by [#10](https://github.com/Town-of-Provincetown/data-catalog/issues/10). Changes to text extraction, proposed interpretations and legal effective dates are separate decisions.
- **Operations.** [#17](https://github.com/Town-of-Provincetown/data-catalog/issues/17) covers evidence and planning. [#34](https://github.com/Town-of-Provincetown/data-catalog/issues/34) covers operational references. Neither project should promote a proposed location to an approved assignment.

The discovery owner adds a separately scoped V1 and V2 pair for any additional active consumer. A tool that uses only private state, a retired build or a third-party display still needs a documented decision about whether it can use a catalog product.
