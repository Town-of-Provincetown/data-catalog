# `sonar` V2 Migration Runbook (#49)

## Before / After Summary

- **Pinned Catalog Release:** `v1.0.0` (`2026-12-14.1`)
- **Pinned Reads (Restricted Metadata-Only):** `survey.harbor-delivery`, `survey.sidescan`, `survey.targets`.
- **Reproducible Review Export:** `products/sonar/v2/recipe.py` preserves target IDs (`Name`), swath/line link IDs (`line_link_id`), and revision switching (`rev0` 796, `extra_rev0` 33, `rev1` 828) while stripping operational coordinates (`Latitude`, `Longitude`, `CSFFile`, `SonarFile`, `PingNum`, `Range`).

## Retained Local Sources & Owners

- **HF/LF Sidescan Mosaics, 302 Swaths, and Target Snippets/Reports:** Retained in controlled Town GIS storage (`Harbormaster GIS Steward`); coordinates and raw sonar pointers remain restricted.

## Verification & Rollback

```bash
python -B -m unittest discover -s products/sonar/v2 -v
```

To roll back, restore the prior `v1.0.0` (`2026-12-14.1`) `pin.json` binding and verify with `tests.consumer.harness rollback`.
