# Provincetown Data Catalog — V2 Migration Report

**Release pinned:** [`v1.0.0`](https://github.com/Town-of-Provincetown/data-catalog/releases/tag/v1.0.0) (`2026-12-14.1`, commit [`65961c8`](https://github.com/Town-of-Provincetown/data-catalog/commit/65961c843694383d19be2aac4217e8196acc9cbb))  
**Baseline:** [`#38`](https://github.com/Town-of-Provincetown/data-catalog/issues/38) ([`migrations/v2/baseline/pin.json`](../migrations/v2/baseline/pin.json), [`matrix.json`](../migrations/v2/baseline/matrix.json))  
**Closeout Ledger:** [`migrations/v2/results/ledger.json`](../migrations/v2/results/ledger.json)  
**Closeout Issue:** [`#71`](https://github.com/Town-of-Provincetown/data-catalog/issues/71)  
**Verified Date:** `2026-12-14`

## Completion Summary

| Metric | Count | Disposition |
| --- | --- | --- |
| Surveyed consumers | **30 / 30** | **22** `verified-adopted`, **8** `excluded-owner-exception` |
| Manifest `reads` bindings | **137 / 137** | **112** `verified-adopted`, **25** `excluded-owner-exception` |
| QGIS Harbor Project layers | **55 / 55** | **41** in scope (`v2/recipe.py`), **14** owner-excluded (`inventory/qgis/scope.json`) |
| V1 release checksums | **43 / 43** | Immutable (`releases/v1/checksums.sha256`) |
| V2 baseline checksums | **6 / 6** | Immutable (`migrations/v2/baseline/baseline.sha256`) |

## Adopted Consumers (22 / 30)

All 22 active consumers are pinned to `v1.0.0` (`2026-12-14.1`):

| Repository | PR | Commit SHA | Issues | Consumers |
| --- | --- | --- | --- | --- |
| `Town-of-Provincetown/tools` | [#6](https://github.com/Town-of-Provincetown/tools/pull/6) | `ef8e61dbf63cf34ecc7245164b37956f78a5c7a4` | `#39`, `#40`, `#42` | `water`, `wind`, `lean` |
| `Town-of-Provincetown/tools` | [#7](https://github.com/Town-of-Provincetown/tools/pull/7) | `d25ff358f69fb7b4e10955b9cfccb442f60dd1ef` | `#70` | `embeds` |
| `Town-of-Provincetown/lex` | [#21](https://github.com/Town-of-Provincetown/lex/pull/21) | `e78d47ab27b09de62b2d3650d70f30818539a558` | `#43` | `lex` |
| `Town-of-Provincetown/design-system` | [#1](https://github.com/Town-of-Provincetown/design-system/pull/1) | `fdd7e20de515e68d7fbf02bd0d0a0d65bcd0c6f3` | `#44` | `design` |
| `Town-of-Provincetown/macmillan` | [#54](https://github.com/Town-of-Provincetown/macmillan/pull/54) | `9497a1dd36e6b7a2ec1f591231b15d2ff383cb7a` | `#46`, `#48`, `#50`, `#52`, `#53`, `#55`, `#58`, `#62`, `#64`, `#66`, `#68` | `world`, `terrain`, `built`, `flood`, `marine`, `weather`, `replay`, `pier`, `relay`, `pack` |
| `Town-of-Provincetown/data-catalog` | [#115](https://github.com/Town-of-Provincetown/data-catalog/pull/115) | `74b0475349ef1602fbb7f2b1b59bd44479efe619` | `#45`, `#47`, `#49`, `#51`, `#57`, `#60` | `parcels`, `bathy`, `sonar`, `habitat`, `marina`, `qgis` |
| `Town-of-Provincetown/data-catalog` | [#114](https://github.com/Town-of-Provincetown/data-catalog/pull/114) | `91d9f1c5e43b5aa48a9560b28400b0f9de171f29` | `#38` | V2 baseline & verification harness |

> **Pending PR:** `Town-of-Provincetown/data-catalog` [PR #116](https://github.com/Town-of-Provincetown/data-catalog/pull/116) (`#113`, searchable read-only Data Catalog Browser and scheduled source health checks) is green with auto-merge enabled, awaiting `@provincetown-harbormaster` approval.

## Owner-Approved Exceptions (8 Consumers + Shared Integration + 14 QGIS Layers)

| Consumer / Scope | Issue | State | Owner Rationale |
| --- | --- | --- | --- |
| `bid` (Bid Manager) | [`#41`](https://github.com/Town-of-Provincetown/data-catalog/issues/41) | `CLOSED COMPLETED` | Bid manager does not need to use the data catalog. |
| `mooring` | [`#54`](https://github.com/Town-of-Provincetown/data-catalog/issues/54) | `CLOSED NOT_PLANNED` | Mooring review and field design projects deferred. |
| `access` | [`#59`](https://github.com/Town-of-Provincetown/data-catalog/issues/59) | `CLOSED NOT_PLANNED` | Chapter 91 waterfront access deferred; restricted files remain outside public catalog. |
| `chart` (PierKeeper) | [`#56`](https://github.com/Town-of-Provincetown/data-catalog/issues/56) | `CLOSED NOT_PLANNED` | Keep Pierkeeper completely separate from the data catalog for now. |
| `towns` (PierKeeper) | [`#61`](https://github.com/Town-of-Provincetown/data-catalog/issues/61) | `CLOSED NOT_PLANNED` | Keep Pierkeeper completely separate from the data catalog for now. |
| `surveys` (PierKeeper) | [`#63`](https://github.com/Town-of-Provincetown/data-catalog/issues/63) | `CLOSED NOT_PLANNED` | Keep Pierkeeper completely separate from the data catalog for now. |
| `inventory` (PierKeeper) | [`#65`](https://github.com/Town-of-Provincetown/data-catalog/issues/65) | `CLOSED NOT_PLANNED` | Keep Pierkeeper completely separate from the data catalog for now. |
| `permits` (PierKeeper) | [`#67`](https://github.com/Town-of-Provincetown/data-catalog/issues/67) | `CLOSED NOT_PLANNED` | Keep Pierkeeper completely separate from the data catalog for now. |
| PierKeeper shared integration | [`#69`](https://github.com/Town-of-Provincetown/data-catalog/issues/69) | `CLOSED NOT_PLANNED` | Keep Pierkeeper completely separate from the data catalog for now. |
| QGIS excluded layers (14 / 55) | [`#20`](https://github.com/Town-of-Provincetown/data-catalog/issues/20) | `preserve_only` | [`inventory/qgis/scope.json`](../inventory/qgis/scope.json): 3 retired QField, 1 temporary session, 10 deferred moorings. |

## Cross-Tool Control Cases

1. **PVHM3 station & timestamp consistency (`passed`):** Both `tools/water-level/catalog-pin.json` and `macmillan/public/data/catalog-pin.json` pin `water.observed` (`max_age_seconds: 1200`), `water.forecast` (`max_age_seconds: 21600`), `water.astronomical` (`max_age_seconds: 86400`), and `water.station-pvhm3` (`nwps_lid: PVHM3`, `coops_station_id: 8446121`, `MLLW` `1983-2001`, UTC source basis, `America/New_York` display) to `2026-12-14.1`.
2. **Building/road IDs & reach grid alignment (`passed`):** `tools/wind-and-tide/catalog-pin.json` and `macmillan/public/data/catalog-pin.json` share identical `property.buildings` (`sha256: 53a46f5f...`), `infrastructure.roads` (`2026-12-14.1`), and `flood.reach` (`sha256: dc0765a3...`) on `EPSG:2249` / `MLLW` (`512x384`, `31.25` ft core / `62.5` ft town).
3. **Synthetic vs. live separation (`passed`):** `wind-and-tide` (`synthetic: true`, `live_weather_active: false`), `design-system` (`demo.workshop`, `synthetic: true`, `is_official_requirement: false`), and `macmillan` (`flood.scenarios` `synthetic: true` vs. `water.*` `synthetic: false`) never present synthetic scenarios as live observations.
4. **Zero secrets in public pins/manifests (`passed`):** Automated scan of `ledger.json`, `releases/v1/manifest.json`, and `products/*/v2/pin.json` found zero credentials, tokens, or API keys.

## Live Deployment URLs

| Surface | URL | HTTP Status (`2026-12-14`) |
| --- | --- | --- |
| Harbor Tools Index | https://town-of-provincetown.github.io/tools/ | `200 OK` |
| Water Level Monitor | https://town-of-provincetown.github.io/tools/water-level/ | `200 OK` |
| Wind & Tide Simulation | https://town-of-provincetown.github.io/tools/wind-and-tide/ | `200 OK` |
| Lex Lean Harbor Edition | https://town-of-provincetown.github.io/tools/lex-lean/ | `200 OK` |
| MacMillan Digital Twin | https://town-of-provincetown.github.io/macmillan/ | `200 OK` |
| Data Catalog Browser | https://town-of-provincetown.github.io/data-catalog/ | Pending PR [#116](https://github.com/Town-of-Provincetown/data-catalog/pull/116) merge |

## Rollback Procedures

- **Immutable catalog:** `releases/v1/**` (`v1.0.0`) and `migrations/v2/baseline/**` remain untouched and checksum-verified; rolling back a consumer never requires mutating the V1 release.
- **Per-consumer rollback:** Each consumer repository pins `v1.0.0` via a single self-contained PR (`tools` #6/#7, `lex` #21, `design-system` #1, `macmillan` #54, `data-catalog` #115). Reverting that PR (or restoring the consumer's pre-pin `catalog-pin.json` / loader) immediately restores the prior behavior without affecting other consumers.

## Verification Commands

```bash
python -B -m scripts.catalog
python -B -m unittest discover -s migrations/v2/results -v
python -B migrations/v2/results/verify_closeout.py --live
shasum -a 256 -c releases/v1/checksums.sha256
```
