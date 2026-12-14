# `marina` V2 Migration Runbook (#57)

## Before / After Summary

- **Pinned Catalog Release:** `v1.0.0` (`2026-12-14.1`)
- **Pinned Reads:** `harbor.reconstruction` and `harbor.float-layout` (SHA-256 verified against `releases/v1/index.json`).
- **Staged Copy Recipe:** `products/marina/v2/recipe.py` creates an isolated staged copy preserving `EPSG:2249` and relative paths, while excluding ephemeral `hand_points` (`mfe101_points.geojson`) and blocking `licensee` PII fields.

## Retained Local Sources & Owners

- **Marina Reconstruction QGS & MacMillan West Float Spaces GeoPackage:** Retained in Town GIS storage (`Harbormaster & Pier Steward`).

## Verification & Rollback

```bash
python -B -m unittest discover -s products/marina/v2 -v
```

To roll back, discard the staged copy directory (`rollback_staged_copy`) while leaving original project files untouched and restore the prior `v1.0.0` (`2026-12-14.1`) `pin.json` binding.
