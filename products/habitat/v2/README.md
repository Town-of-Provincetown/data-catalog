# `habitat` V2 Migration Runbook (#51)

## Before / After Summary

- **Pinned Catalog Release:** `v1.0.0` (`2026-12-14.1`)
- **Approved Reference Reads:** `coast.habitat`, `boundaries.reference`.
- **Candidate Metadata-Only Reads:** `coast.eelgrass-survey` (`LineString`, `EPSG:6348`, distinct from MassDEP polygons), `chart.archive` (NOAA 13249_1.KAP Ed. 13 / 2007, strictly non-navigational, vertical positive `down`).

## Retained Local Sources & Owners

- **Habitat.gdb (~92.8 MB), Census 500k shapefiles (~145.3 MB), CCS eelgrass shapefile, and NOAA 13249_1.KAP:** Retained in controlled Town GIS storage (`Harbormaster GIS Steward`).

## Verification & Rollback

```bash
python -B -m unittest discover -s products/habitat/v2 -v
```

To roll back, restore the prior `v1.0.0` (`2026-12-14.1`) `pin.json` binding and verify with `tests.consumer.harness rollback`.
