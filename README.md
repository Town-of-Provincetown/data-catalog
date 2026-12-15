# Provincetown Data Catalog

The Town will maintain a shared register of the data behind its tools. A map, a tide graph and a field project should be able to use the same approved release of a layer and explain where it came from.

**[V1 is published](https://github.com/Town-of-Provincetown/data-catalog/releases/tag/v1.0.0)** at [65961c8](https://github.com/Town-of-Provincetown/data-catalog/commit/65961c843694383d19be2aac4217e8196acc9cbb). The frozen inventory has 30 manifests and 80 records for 79 logical datasets. It contains 67 approved records, 11 candidates and 2 exclusions. Existing tools still use their original sources.

Read the [scope decisions after publication](docs/inventory.md#v1-closeout) before using the release. The original survey raster is authoritative. Moorings, Chapter 91 and four QGIS bindings are deferred. Published counts include historical evidence.

| Milestone | Deliverable | Completion test |
| --- | --- | --- |
| [V1 · Inventory and publish](https://github.com/Town-of-Provincetown/data-catalog/milestone/1) | A complete tool-to-source inventory, stable identifiers, reusable data products and a versioned public catalog. | Every input has a disposition. A new reader can reproduce or resolve each approved release. Existing tools are unchanged. |
| [V2 · Rewire the tools](https://github.com/Town-of-Provincetown/data-catalog/milestone/2) | Each active tool, project and export consumes its approved catalog inputs. | A comparison against the old version passes, access rules hold, and rollback has been tested. All exceptions have owners and reasons. |

## Where to start

Read the [agent instructions](AGENTS.md), [record and manifest format](docs/standards/README.md) and [review policy](docs/governance.md). Run the [five local checks](scripts/catalog/README.md) before opening a pull request against `production`.

- **V1 Release Bundle (`v1.0.0`):** Review the [published notes](https://github.com/Town-of-Provincetown/data-catalog/releases/tag/v1.0.0), [release manifest](releases/v1/manifest.json), [catalog index](releases/v1/index.json), [coverage report](releases/v1/coverage.json), and [SHA-256 checksums](releases/v1/checksums.sha256).
- **V1 Audits & Inventory:** Inspect the [inventory and issue map](docs/inventory.md), [consumer census and coverage ledger](docs/coverage.md), [staff GIS register reconciliation](docs/gis-register.md), and [V1 edition reconciliation report](reports/reconciliation/v1-reconciliation.md). Follow the [publication and migration guide](docs/plan.md) for data rules.
- **V2 Transition:** [Pin the release for V2 (`#38`)](https://github.com/Town-of-Provincetown/data-catalog/issues/38). Follow the **Blocked by** relationships on each issue before switching consumers. The [V2 migration report](docs/migration-report.md) and [closeout ledger](migrations/v2/results/ledger.json) ([`#71`](https://github.com/Town-of-Provincetown/data-catalog/issues/71)) account for all 30 surveyed consumers (22 adopted, 8 owner-approved exceptions) and 137 manifest `reads` bindings. The read-only Catalog Browser will be published at https://town-of-provincetown.github.io/data-catalog/ once [PR #116](https://github.com/Town-of-Provincetown/data-catalog/pull/116) merges.

## Who maintains what

1. **Source custodians** maintain originals. NOAA publishes water levels. Town GIS and assessing staff maintain property records. Survey deliveries stay intact. The staff GIS register continues to track source files, working layers, projects and exports.
2. **The catalog** gives each logical dataset a stable ID and each edition a version. It records attribution, terms, transformations, spatial and time references, quality limits and the approved way to retrieve that edition. A public entry may describe a provider service or approved derivative. Restricted content stays in its authorized system.
3. **Tools** choose the relevant layers, time, location and presentation. A standalone app may package a pinned offline copy. A live view may use an approved provider through a shared specification. Both must be traceable to their inputs.

## First applications

- **Water Level and Wind & Tide** need distinct records for observed water, astronomical predictions, forecasts including surge, and simulations. A shared time axis does not turn a scenario into an observation.
- **MacMillan and Wind & Tide** can use one versioned building layer and related road and flood grids. A connected-water grid describes a model at a stated resolution. It cannot establish wave runup at a doorway.
- **QGIS, Google Earth and web maps** can use different representations of the same parcel edition. Preserve the original geometry, record the reprojection, and keep a parcel identifier separate from an address or building ID.
- **PierKeeper** can reuse chart and boundary references while each municipality retains control of its operational records. Public software does not imply public records.

## Reproduce the full V1 verification

Start with the [Python environment for the five checks](scripts/catalog/README.md). Full survey tests also need a sibling `macmillan` checkout containing commit `ce8cd11f2c808cd21b86dc03d2a6b828a6fbebf0`. Without it, seven source comparisons skip. The pier and coordinate tests need the [NOAA New England transformation grid](https://cdn.proj.org/us_noaa_nehpgn.tif). Without it, PROJ can silently fall back to a different operation. Keep the grid outside Git and verify it before use.

Run from the repository root in Bash with the environment activated.

```bash
set -eo pipefail
export PROJ_USER_WRITABLE_DIRECTORY="$(mktemp -d)"
grid="$PROJ_USER_WRITABLE_DIRECTORY/us_noaa_nehpgn.tif"
curl -fsSL https://cdn.proj.org/us_noaa_nehpgn.tif -o "$grid"
echo "e243921d524576f4fd2826eb25da4cda278acb62702ff5e8115620661961af6d  $grid" | sha256sum -c -
git -C ../macmillan cat-file -e ce8cd11f2c808cd21b86dc03d2a6b828a6fbebf0^{commit}
python -B -m scripts.catalog
python -B -m unittest $(git ls-files 'products/*/test_*.py')
for suite in tests/reference registry/relationships releases/v1; do
  python -B -m unittest discover -s "$suite"
done
sha256sum -c releases/v1/checksums.sha256
```

The release tests compare two independent builds with the frozen assets. The closeout run covered 147 tests with no skips and verified 43 checksums. These checks do not establish live provider availability or authorize a consumer migration.

## V3 Operational Forecasts and Monitoring

Milestone 3 adds synchronized operational wind, wave, and mean sea level pressure subsets alongside existing NOAA PVHM3 water levels and CO-OPS 8446121 tide predictions:

- **Reference Client:** https://town-of-provincetown.github.io/data-catalog/forecast/
- **Shared Format & Operations:** [Forecast format](docs/forecast/format.md) · [Wind evaluation](docs/forecast/wind-evaluation.md) · [Wave evaluation](docs/forecast/wave-evaluation.md) · [Pressure evaluation](docs/forecast/pressure-evaluation.md) · [Freshness and outage runbook](docs/operations/forecast-monitoring.md)

```bash
python -B -m forecast.cli monitor --output browser/data/operational-health.json
```

## Working in parallel

Start with [the V2 baseline](https://github.com/Town-of-Provincetown/data-catalog/issues/38) or the issue map. Claim one issue and work on one branch. Each assignment names its writable paths and prerequisites. Use a separate pull request for shared files. The release owner builds the combined index from individual contributions.

During V1, add approved copies, transformations and references here. Leave consumer code, live services, project bindings and source files alone. During V2, change one consumer at a time under its own repository or department review process.

**Public repository.** Keep internal paths, credentials, private links, personal information, unapproved survey files and operational records out of commits, issue bodies, screenshots and logs. When rights are uncertain, retain the evidence privately and record the review needed.

## Release level

GA. Water Level and other downstream consumers depend on verified public records and forecast cycles. Only a human can change this classification. Preserve the production PR, code-owner, linear-history and five-check requirements.

The proposed release workflow confines scheduled jobs to candidate artifacts. Inspect a refresh and promote its reviewed files through development and a staging PR. The publisher requires the production and staging trees to match, verifies the public preview against the package and requests a GitHub deployment review in catalog-production. Any changed source, live preview or expired dataset stops publication. Recovery uses the retained preview containing the prior public root, subject to marker, checksum and freshness checks. An incident leaves production-hold in place for review. The branch migration alone does not establish live enforcement.

To propose a new cycle, run `python -B -m scripts.forecast_candidate pin RUN_ID` with the authenticated operator CLI after a successful staging or production refresh. Commit only the resulting forecast/release-candidate.json for a data-only change. Keep the pinned verification ledger and reference samples unchanged. The preview and publication jobs verify the run, source, attempt, archive SHA-256, forecast checksums, schema and expiry before substituting the forecast data into the working package. A rerun or expired artifact requires a new pin. Verify the Pages package digest in the review summary.

During cutover, github-pages requires petergene review to prevent legacy scheduled writers from publishing unreviewed data. Do not approve a legacy writer as a substitute for the tested candidate. The new publisher runs only on production in catalog-publisher. Its separate catalog-production approval job covers the SHA and staged digest. The failed release can restore its own verified archive without another review.
