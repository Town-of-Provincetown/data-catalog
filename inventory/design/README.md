# Survey #11 — Design System Workshop (`design`)

- **Inspected source**: `Town-of-Provincetown/design-system` on `origin/main` (commit `a4dd5acb827db218912da8bbe1a15337b9a5d136`), GitHub Pages `https://town-of-provincetown.github.io/design-system/`.
- **Inspected files**: `README.md`, `workshop.js`, `identity.js`, `motion.js`, `artwork.py`, `bundle.py`, `export.cjs`, `tokens.css`, `styles.css`, `tests/workshop.py`.

## 1. Separation of Data Examples vs Presentation & Preferences

| Category | Workshop Source | Catalog Disposition |
| --- | --- | --- |
| Illustrative Water series (`6 AM`–`6 PM` ET, `0.86`–`10.26` ft, Observed/Forecast split) | `workshop.js` (`readings()`) | Cataloged in `demo.workshop` (`synthetic: true`, `meaning: "example"`) |
| Illustrative Land pier stops (`Town landing`, `Harbor office`, `Ferry dock` + diagram %) | `workshop.js` (`stops`, `pier()`) | Cataloged in `demo.workshop` (`synthetic: true`, `meaning: "example"`) |
| Illustrative Services checklist (3 overview steps + `Vehicle registration`, `Proof of residency`) | `workshop.js` (`permit()`) | Cataloged in `demo.workshop` (`synthetic: true`, `meaning: "example"`) |
| Color families, direction themes, CSS tokens, WOFF2 fonts, SVG marks, motion curves, contour art | `identity.js`, `motion.js`, `artwork.py`, `tokens.css`, `icons/`, `assets/` | **Excluded** (presentational branding & animation assets) |
| Browser `localStorage` state, saved favorites, mixer choices, exported notes/CSS | `workshop.js` (`ppc-saved`, `ppc-notes`, `ppc-mix`, `exportNotes()`, `exportCSS()`) | **Excluded** (local-only browser preferences / notes) |

## 2. Safeguards & Limitations

- All rows in `products/design/data/workshop-examples.json` carry `synthetic: true` and `is_official_requirement: false`.
- Examples are strictly offline and deterministic (`tests/workshop.py` verifies single-document offline loading with zero external network requests).
- Water readings (`0.86, 3.21, 8.42, 10.26, 8.04, 3.61, 1.16` ft and `round(ft * 0.3048, 2)` m) are illustrative design-study values, not NOAA `PVHM3`/`8446121` observations.
- Land stops are fictional diagram coordinates (`top`/`left` percentages on a 340x240 SVG), not surveyed GIS positions.
- Services permit steps and requirement items are illustrative UI copy and imply no official Town permitting rule.

## 3. V1-to-V2 Mapping

| Workshop Component | V1 Catalog ID (`2026-12-14.1`) | V2 Target (`#44`) |
| --- | --- | --- |
| `workshop.js` Water, Land, and Services example datasets | `demo.workshop` | Keep offline synthetic fixtures decoupled from live `water`, `pier`, and `permits` products |
