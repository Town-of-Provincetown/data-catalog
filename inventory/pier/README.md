# MacMillan Pier Inspection & GIS Registry (`pier`, #28)

- **Inspected revisions**:
  - `Town-of-Provincetown/macmillan@origin/prod` (`ce8cd11f2c808cd21b86dc03d2a6b828a6fbebf0`): `public/data/pier/{macmillan_pier.json,macmillan_pier_reference.geojson,infra_points.geojson,infra_lines.geojson}`, `pipeline/{export_pier_gis_ref.py,extract_pier_fixture.py}`, `src/pier/{buildMacMillanPier.ts,profileGeometry.ts,sectionPlane.ts}`, `src/sim/pierInfra.ts`, `src/ui/section.ts`, `docs/pier-section.md`, `scripts/{verify_section.mjs,verify_infra.py}`
  - `Town-of-Provincetown/macmillan@origin/main` (`501ac42a85657de0b0e541d6511b099fa470f9f4`): `src/pier/` (note: `origin/main` lacks `proposalVolumes`/`proposalFootprints` in `profileGeometry.ts` and `revealSupportInteriors` in `sectionPlane.ts`)

## Owned Products & Provenance Distinction

| Catalog ID | Edition | Role / Kind | Coverage & Clearance |
| --- | --- | --- | --- |
| `infrastructure.pier` | `2026-12-14.1` | `file` (`data/pier_reference.geojson`) | `93` public-safe Town features: `14` pier decks/floats/buildings, `70` bent centerlines (`1..70`), and `9` BCE control points (`A..I`). Excludes `west_float_1w..10w` licensee names and private `deck_mac16_wharf`. |
| `infrastructure.asset-registry` | `2026-12-14.1` | `metadata` (`candidate`, `restricted`) | Access-controlled schema/metadata for `22` operational pier infrastructure assets (`17` point assets + `5` under-deck/buried lines) across `5` utility systems (`electrical`, `water`, `sewer`, `ice`, `mechanical`). Exact operational coordinates and SCADA identifiers are withheld pending Town security clearance. |

### Surveyed vs Modeled vs User-Imported Distinction
1. **Surveyed / As-Built**:
   - `2018 BCE Stamped Drawing 33925-01` control points `A–I` (`EPSG:2249` <-> Pier-local `(x_p, z_p)` with `E0=1013485.78`, `N0=2846356.57`, `S0=291.05`, `AZ_DEG=129.2025`).
   - `2003 As-Built TP-090` bents `1–54` (Approach STA `0+09..9+29`, `width=56.0` ft / `76.0` ft bumpout; Main STA `9+34..12+18`, `width=81.67` ft, bent `47` at `s=1048.21`, `deckEl=16.53` ft MLW) and T-Head bents `55–70` (`x=-10.5..364.5` ft, `z=1221.93..1281.93` ft, `deckElNorth=16.28` vs `deckElSouth=17.28` ft MLW).
   - `2025 CCS 50cm` bathymetry subset (`40,385` valid 6-ft cells in `ccsBathy`, converted via `NAVD88_IN_MLW = 4.95`).
2. **Modeled / Conceptual**:
   - Flat T-Head 3D deck simplification (`16.75` ft MLW) vs surveyed north/south elevations (`16.28`/`17.28` ft MLW).
   - Zone-level inspection ratings (`approach`, `main`, `thead`, etc.) — no individual pile condition is inferred.
   - Conceptual Oct 2026 Foth Phase 1 proposal envelopes (`proposalVolumes`: `+190'` Wave Attenuator, North/South Fishing Floats, Catch-Storage & Ice Bldg) — footprint comparison only, not engineering elevations.
3. **User-Imported**:
   - Browser-local GeoJSON/KML files loaded at runtime via `pierInfra.ts:importGeoJsonText()` (`EPSG:4326` or `EPSG:2249` auto-detection); never bundled into `macmillan_pier_reference.geojson` or offline meeting packs.
