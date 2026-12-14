# V2 Release Baseline (`v1.0.0`)

This directory pins the immutable V1 release baseline (`v1.0.0`, canonical edition `2026-12-14.1`) for [Milestone 2](https://github.com/Town-of-Provincetown/data-catalog/milestone/2) under [#38](https://github.com/Town-of-Provincetown/data-catalog/issues/38). Keep every file in this directory **immutable** after `#38` merges so [#71](https://github.com/Town-of-Provincetown/data-catalog/issues/71) can reconcile all consumer migrations against a fixed baseline.

## Pinned Release & Assets

- **Release Tag:** [`v1.0.0`](https://github.com/Town-of-Provincetown/data-catalog/releases/tag/v1.0.0) (commit `65961c843694383d19be2aac4217e8196acc9cbb`)
- **Baseline Production Commit:** `1c81d5fc22753d4911ac836ec5376645bcff5dec`
- **Catalog Schema Version:** `1`
- **Canonical Edition:** `2026-12-14.1`
- **Frozen V1 Counts:** `80` records across `79` logical IDs (`67` approved, `11` candidate, `2` excluded), `30` consumer manifests (`137` `reads` edges), `39` `file` artifacts, `9` verified service endpoints.

| Asset | Bytes | SHA-256 |
| --- | ---: | --- |
| `index.json` | 331,118 | `b271f083aa2c37adfce920764b4778e31dab6a93579ea6a2851fc96fdcf99633` |
| `coverage.json` | 771 | `f1d44a433ac18717ee9bdf0f69efbe70e9045010f53c410984edce7671f553b2` |
| `summary.md` | 4,746 | `cf7581fa25e21c018343e2cea8e83868e5d84e0417f059b81a796cb867a2d325` |
| `manifest.json` | 27,626 | `36d75be42a997124585fce04d2806efa8b1980553dc05ef3f37eb1427a06a772` |
| `checksums.sha256` | 4,702 | `86a22a5c63ba3ecc6c06d8576fb7bb0190abc70ceee815047639f52d53616520` |

## Clean-Environment Resolution

Resolve and verify the published release outside any consumer checkout:

```bash
tmp=$(mktemp -d /private/tmp/v1-resolve-XXXXXX)
gh release download v1.0.0 --repo Town-of-Provincetown/data-catalog --dir "$tmp"
(cd "$tmp" && shasum -a 256 index.json coverage.json summary.md manifest.json checksums.sha256)
```

Verify baseline immutability inside `data-catalog`:

```bash
shasum -a 256 -c migrations/v2/baseline/baseline.sha256
```

## Pin, Update, and Rollback Procedures

| Runtime | Pin | Update | Rollback |
| --- | --- | --- | --- |
| **Static pages** | Pin `v1.0.0`, asset digests, and `id@edition` in build config/manifest; verify with `tests.consumer.harness version`. | Publish a new immutable `YYYY-MM-DD.N` edition, run `compare`, and bump pin in a dedicated PR. | Revert pin PR or re-point to `2026-12-14.1` / `v1.0.0` and redeploy; verify with `rollback`. |
| **Services** | Pin `v1.0.0` service descriptor (URL, station/params, UTC basis, `max_age_seconds`); keep credentials out of public builds. | Test updated descriptor with `stale-feed` and `unavailable-input` before switching prod config. | Restore prior pinned service adapter/endpoint version and redeploy; re-verify `stale-feed` and `confidentiality`. |
| **Desktop projects** | Work only on an isolated `.qgz` copy; bind relative paths to source-tier mirrors verified via `products/bathy/verify_source.py` and `inventory/qgis/scope.json`. | Update layer paths in the staged copy for the 41 in-scope rows; leave excluded layers untouched. | Keep original `.qgz` untouched; discard or revert staged copy to restore prior bindings. |
| **Offline builds** | Build from pinned `v1.0.0` `file` artifacts (`releases/v1/checksums.sha256`), embed `pin_id` + SHA-256 manifest, label `synthetic: true` fixtures. | Rebuild offline bundle from updated tag, verify all digests with `offline`, and test with no network. | Restore prior signed offline HTML / Cache Storage bundle and matching `v1.0.0` manifest. |

## Owner-Approved Exceptions

- **Moorings (`#17` / `#54`) & Chapter 91 (`#19` / `#59`):** Excluded from V2 migration and completion requirements (`closed NOT_PLANNED`). Preserve historical evidence without creating replacement tickets or requiring owner input.
- **Main QGIS Project (`#20` / `#60`):** Per [`inventory/qgis/scope.json`](../../../inventory/qgis/scope.json), exclude the 3 retired QField links (`[3, 6, 26]`), temporary `hand_points` (`[54]`), and 10 deferred mooring rows (`[9, 16, 18, 27, 32, 48, 49, 50, 51, 53]`). `41` of `55` rows remain in V2 scope.
- **Bathymetry (`#14` / `#47`):** Per [#14](https://github.com/Town-of-Provincetown/data-catalog/issues/14) (PR #110), only the original 50 cm CCS GeoTIFF (`terrain.bathymetry-survey`) is authoritative and cleared for public redistribution; verify local copies with `python3 products/bathy/verify_source.py <raster.tif>`. Retain `terrain.bathymetry-edited` as a restricted display derivative and preserve existing project bindings.

## Files in This Baseline

- [`pin.json`](pin.json) — Machine-readable `v1.0.0` pin, fixture references, exceptions, and procedures.
- [`matrix.json`](matrix.json) / [`matrix.md`](matrix.md) — Read-only baseline matrix of all `30` surveyed consumers (`28` active, `2` deferred) and `137` manifest `reads` bindings (`0` missed consumers).
- [`write-boundaries.json`](write-boundaries.json) / [`write-boundaries.md`](write-boundaries.md) — Disjoint writable paths per V2 issue (`#38`–`#71`, `#113`), reserving `#68`, `#69`, `#70`, and deployment configs.
- [`baseline.sha256`](baseline.sha256) — SHA-256 digests for all baseline files.

## Running Consumer Verification

Use [`tests/consumer/harness.py`](../../../tests/consumer/README.md) to run `version`, `stale-feed`, `unavailable-input`, `confidentiality`, `offline`, `rollback`, `compare`, and `evidence` checks, and post the sanitized output on the consumer's own V2 issue.
