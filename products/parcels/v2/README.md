# `parcels` V2 Migration Runbook (#45)

## Before / After Summary

- **Pinned Catalog Release:** `v1.0.0` (`2026-12-14.1`)
- **Approved Public Reads:** `property.parcels`, `property.assessments`, `property.addresses` (SHA-256 verified against `releases/v1/index.json`).
- **Candidate Metadata-Only:** `property.parcel-exports` (`candidate`, `restricted`, `redistribution: prohibited`).
- **Quarantined Excluded:** `property.structures-2025` (`excluded`; `structures25` absent in Town holdings, buildings owned by `built` / `property.buildings`).
- **Reproducible Exports:** `products/parcels/v2/recipe.py` joins cleared sample inputs strictly on `LOC_ID`, enforces the PII denylist (`OWNER1`, `OWN_ADDR`, etc.), and builds both full and lightweight `EPSG:4326` KML/KMZ exports.

## Retained Local Sources & Owners

- **MassGIS M242 FY26 & Town `parcels20`:** Retained in Town GIS storage (`Harbormaster GIS Steward`).
- **MassGIS FY26 KMZ/DBF working exports:** Retained in controlled Town GIS storage pending removal of owner/mailing popup fields.

## Verification & Rollback

```bash
python -B -m unittest discover -s products/parcels/v2 -v
```

To roll back, restore the prior `v1.0.0` (`2026-12-14.1`) `pin.json` binding and verify with `tests.consumer.harness rollback` (the immutable `v1.0.0` catalog remains unchanged).
