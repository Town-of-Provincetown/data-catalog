# `bathy` V2 Migration Runbook (#47)

## Before / After Summary

- **Pinned Catalog Release:** `v1.0.0` (`2026-12-14.1`)
- **Pinned Reads (Metadata-Only):** `survey.harbor-delivery`, `terrain.bathymetry-survey` (authoritative 50 cm CCS GeoTIFF, cleared for public redistribution per #14), `terrain.bathymetry-edited` (restricted working display derivative with 8 internal IFDs).
- **Source Verification:** `products/bathy/v2/recipe.py` integrates `products/bathy/verify_source.py` (`matches`) so `2025_PtownH_bathy_50cm_rev0.tif` copies are unambiguously classified by byte size + SHA-256; ambiguous rasters are blocked and `terrain.bathymetry-edited` is blocked from `public_export`.

## Retained Local Sources & Owners

- **CCS 50 cm Source GeoTIFF (`89,712,367` bytes) & Working GeoTIFF (`120,650,393` bytes):** Retained in authorized Town GIS storage (`Harbormaster GIS Steward`).
- **CRS & Vertical Datum:** `EPSG:6348` (`metre`), `NAVD88` (`m`, positive up).

## Verification & Rollback

```bash
python -B -m unittest discover -s products/bathy/v2 -v
```

To roll back, restore the prior `v1.0.0` (`2026-12-14.1`) `pin.json` binding and preserve existing project bindings (`terrain.bathymetry-edited` for `gis-reg-25`/`26`, `terrain.bathymetry-survey` for `gis-reg-24`/`27`).
