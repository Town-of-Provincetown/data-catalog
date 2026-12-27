# Town of Provincetown Data Catalog Browser

Live URL: https://town-of-provincetown.github.io/data-catalog/

A standalone, read-only static browser for the Town of Provincetown data catalog (`v1.0.0`, edition `2026-12-14.1`), built from immutable release artifacts (`releases/v1/index.json`, `releases/v1/manifest.json`) and V2 baseline/migration evidence (`migrations/v2/baseline/matrix.json`, optional `migrations/v2/results/ledger.json`).

## Features

- **Release & Derived Counts**: Displays release version (`v1.0.0`), canonical edition (`2026-12-14.1`), and distinguishes **79 logical datasets** from **80 editions**, alongside **30 surveyed tools** (`28 active`, `2 deferred`).
- **Search & Multi-Faceted Filtering**: Filter by data domain, provider, consumer tool, review status (`approved`, `candidate`, `excluded`), and source health (`fresh`, `stale`, `failed`, `overdue`, `unknown`, `reachable`, `unreachable`).
- **Plain-Language Coverage & Quality**: Displays geographic bounds, CRS, resolution, time coverage, known gaps, quality limits, and update cadence, marking absent fields explicitly as `Unknown`.
- **Bidirectional Navigation**: Navigate Dataset → Tools and Tool → Inputs, distinguishing `Surveyed` dependencies from `Verified adoption` (when `migrations/v2/results/ledger.json` is present) and preserving deferred/excluded work from `#38` (`mooring`, `access`, and 14 excluded QGIS rows).
- **Independent Source Health**: Evaluates each approved public dataset separately (e.g., `water.observed` 20-minute limit vs `water.forecast` 6-hour limit on NOAA PVHM3) while excluding private/restricted/candidate-restricted endpoints and credentials.

## Build & Refresh

The default build uses only the Python standard library. Run it from the repository root to rebuild `browser/data/` without modifying `releases/v1/**`.

```bash
python -B -m browser.build
```

To include a reviewed V4 observation supplement and observation health snapshot, first install the [catalog validation dependencies](../scripts/catalog/README.md) in your Python environment.

```bash
python -B -m browser.build \
  --supplement releases/supplements/v4-usgs-macmillan/2026-12-15.1.json \
  --observation-health browser/data/observation-health.json
```

Run scheduled/on-demand source health checks for all approved public endpoints:

```bash
python -m scripts.health.check_sources
```

Run a single dataset check manually:

```bash
python -m scripts.health.check_sources --dataset water.observed
```

The published site includes the reviewed [harbor weather history](../releases/supplements/v6-weather-harbor-archive/2026-12-24.1.json). `scripts/verify-preview.sh` selects it.

## Scheduled Checks & Manual Rerun

- **GitHub Pages Deploy**: `.github/workflows/catalog-pages.yml` builds, verifies, stages, and deploys `browser/` to GitHub Pages on push to `production` or via `workflow_dispatch`. It is the sole workflow permitted to publish to GitHub Pages.
- [Railway](../deploy/railway/catalog/README.md) checks catalog sources every six hours, monitors operational feeds every 15 minutes and refreshes forecast models hourly. The jobs keep their reports and verified forecast cycles in private storage for release review.
- The manual `catalog-health.yml` workflow supports an optional `dataset` input and uploads an isolated candidate artifact; it does not deploy GitHub Pages.

## Who Investigates Failures

- **Primary**: `@provincetown-harbormaster` (Harbor Tools & Data Catalog maintainer) and `@petergene`.
- **Upstream Provider Outages**: Check the `failure_reason` and `affected_tools` in `browser/data/health.json` (or the Catalog Health Checks workflow artifact) and verify the upstream provider status (NOAA NWPS/CO-OPS, NWS KPVC, Open-Meteo, MassGIS, Town of Provincetown).

## Rollback Procedure

1. The browser and health outputs are strictly isolated from immutable `releases/v1/**` and `migrations/v2/baseline/**`.
2. To return immediately to the previous V1-only index without supplements, rebuild with `python -B -m browser.build` (omitting `--supplement`) or revert the PR commit on `production` (`git revert <sha>`) and let `.github/workflows/catalog-pages.yml` redeploy.
3. If `browser/data/observations.json`, `browser/data/health.json`, or the Observation API is unavailable, the browser degrades gracefully and continues serving all core V1 catalog and dependency metadata.

## Woodblock preview

Serve the browser folder and open `/?embed=woodblock&layout=v1` to use Explore. At the normal URL the standalone browser keeps its existing interface. To test inside Woodblock, mount this folder at `/data-catalog/` on the same origin as Woodblock and visit `/woodblock/#/data-catalog`. `woodblock.json` lists the five tabs as WoodBlock sections. `explore/routes.js` turns each tab, subject, data type and provider into an address such as `#/data-catalog/datasets/weather` or `#/data-catalog/providers/town-of-provincetown/harbor-tools`. WoodBlock keeps the history through the Design System's [tool connection](https://github.com/Town-of-Provincetown/design-system/blob/production/kit/v1/tool.js). Search text, sorting and the Datasets checkboxes stay local to the frame. A WoodBlock release that lists no catalog sections opens the frame without a hash, and links then keep their own history inside it.

Addresses come from display names. Renaming a provider or data type changes its links, and an old link then opens the tab. `node --test tests/browser/test_routes.mjs` checks that every view has a distinct address.

`explore/model.js` maps release records to discovery labels. A dataset may appear under several subjects, providers or services. Provider totals count distinct editions in the result set. Only NOAA has an office tree in this iteration. Other providers group records by subject. Station identifiers linked from NOAA records are separate from observation stations loaded from supplements. Surveyed dependencies do not establish verified adoption. The source health date comes from the local snapshot.

Run `python scripts/explore_samples.py` to regenerate the three visual samples from their checked public distributions. The generator validates the distribution digest, review status and redistribution permission. The browser checks these again against the loaded record before showing a preview. No sample changes a release artifact.

With Playwright installed and the browser folder served on port 3000, run
`TEST_ORIGIN=http://127.0.0.1:3000/ node tests/browser/explore.cjs`. Set `CHROMIUM_EXECUTABLE` to use an installed Chromium binary. The test covers standalone loading, the embedded navigation, filters, provider counts and sample details at three widths.

## WoodBlock Browse template

The embedded Explore route uses the Design System's Browse v1 module and
stylesheet. The standalone browser remains independent. The source commit
is recorded in [SOURCE.txt](explore/vendor/SOURCE.txt) alongside the license.
Make shared layout changes in Design System, then run these commands from
the catalog repository with a local Design System checkout.

```sh
python3 scripts/sync_browse.py ../design-system --revision <commit>
python3 scripts/sync_browse.py ../design-system --check
node tests/browser/explore.cjs
```
