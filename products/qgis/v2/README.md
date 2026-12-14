# `qgis` V2 Migration Runbook (#60)

## Before / After Summary

- **Pinned Catalog Release:** `v1.0.0` (`2026-12-14.1`)
- **Pinned Reads:** All 13 upstream `qgis` reads from `inventory/qgis/dependencies.json` (with SHA-256 verification on `file` artifacts).
- **Scope Enforcement:** Enforces `inventory/qgis/scope.json` (`41` in-scope rows, `14` excluded rows untouched: 3 retired QField links `[3, 6, 26]`, temporary `hand_points` `[54]`, and 10 deferred mooring rows `[9, 16, 18, 27, 32, 48, 49, 50, 51, 53]`).
- **Staged `.qgz` Copy Migration:** `products/qgis/v2/recipe.py` creates an isolated `.qgz` copy, updates relative paths for in-scope layers only, and leaves excluded rows untouched.

## Retained Local Sources & Owners

- **Pier and Harbor QGIS Project (`projects.harbor`):** Retained in Town GIS storage (`Harbormaster GIS Steward`); internal directory hierarchies remain redacted.

## Verification & Rollback

```bash
python -B -m unittest discover -s products/qgis/v2 -v
```

To roll back, discard the staged `.qgz` copy (`rollback_staged_qgz`) while keeping the original `.qgz` untouched and restoring the prior `v1.0.0` (`2026-12-14.1`) `pin.json` binding.
