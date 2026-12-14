# Provincetown Data Catalog

The Town will maintain a shared register of the data behind its tools. A map, a tide graph and a field project should be able to use the same approved release of a layer and explain where it came from.

**Status** — Planning and inventory. No catalog data release is available yet. Existing tools continue to use their current sources.

| Milestone | Deliverable | Completion test |
| --- | --- | --- |
| [V1 · Inventory and publish](https://github.com/Town-of-Provincetown/data-catalog/milestone/1) | A complete tool-to-source inventory, stable identifiers, reusable data products and a versioned public catalog. | Every input has a disposition. A new reader can reproduce or resolve each approved release. Existing tools are unchanged. |
| [V2 · Rewire the tools](https://github.com/Town-of-Provincetown/data-catalog/milestone/2) | Each active tool, project and export consumes its approved catalog inputs. | A comparison against the old version passes, access rules hold, and rollback has been tested. All exceptions have owners and reasons. |

## Where to start

Read the [agent instructions](AGENTS.md), [record and manifest format](docs/standards/README.md) and [review policy](docs/governance.md). Run the [five local checks](scripts/catalog/README.md) before opening a pull request against `production`.

The [inventory and issue map](docs/inventory.md) pairs 30 initial surveys with 30 migrations. Start the [record definitions](https://github.com/Town-of-Provincetown/data-catalog/issues/1), [consumer census](https://github.com/Town-of-Provincetown/data-catalog/issues/2) and [GIS reconciliation](https://github.com/Town-of-Provincetown/data-catalog/issues/3) in parallel. Each tool owner can trace inputs during that work. Follow the [publication and migration guide](docs/plan.md) for data rules.

[Publish V1](https://github.com/Town-of-Provincetown/data-catalog/issues/37) after all inventory, standardization and validation work passes. Then [pin the release for V2](https://github.com/Town-of-Provincetown/data-catalog/issues/38). Follow the **Blocked by** relationships on each issue before switching consumers. The [final migration report](https://github.com/Town-of-Provincetown/data-catalog/issues/71) accounts for every active tool and approved exception.

## Who maintains what

1. **Source custodians** maintain originals. NOAA publishes water levels. Town GIS and assessing staff maintain property records. Survey deliveries stay intact. The staff GIS register continues to track source files, working layers, projects and exports.
2. **The catalog** gives each logical dataset a stable ID and each edition a version. It records attribution, terms, transformations, spatial and time references, quality limits and the approved way to retrieve that edition. A public entry may describe a provider service or approved derivative. Restricted content stays in its authorized system.
3. **Tools** choose the relevant layers, time, location and presentation. A standalone app may package a pinned offline copy. A live view may use an approved provider through a shared specification. Both must be traceable to their inputs.

## First applications

- **Water Level and Wind & Tide** need distinct records for observed water, astronomical predictions, forecasts including surge, and simulations. A shared time axis does not turn a scenario into an observation.
- **MacMillan and Wind & Tide** can use one versioned building layer and related road and flood grids. A connected-water grid describes a model at a stated resolution. It cannot establish wave runup at a doorway.
- **QGIS, Google Earth and web maps** can use different representations of the same parcel edition. Preserve the original geometry, record the reprojection, and keep a parcel identifier separate from an address or building ID.
- **PierKeeper** can reuse chart and boundary references while each municipality retains control of its operational records. Public software does not imply public records.

## Working in parallel

Start with [the open V1 issues](https://github.com/Town-of-Provincetown/data-catalog/milestone/1) or the issue map. Claim one issue and work on one branch. Each assignment names its writable paths and prerequisites. Use a separate pull request for shared files. The release owner builds the combined index from individual contributions.

During V1, add approved copies, transformations and references here. Leave consumer code, live services, project bindings and source files alone. During V2, change one consumer at a time under its own repository or department review process.

**Public repository.** Keep internal paths, credentials, private links, personal information, unapproved survey files and operational records out of commits, issue bodies, screenshots and logs. When rights are uncertain, retain the evidence privately and record the review needed.
