# Working on the Provincetown Data Catalog

Before choosing a branch or editing, read the [Town CI/CD standard](https://github.com/Town-of-Provincetown/.github/blob/production/CI-CD-standard.md) on `production`. State the standard revision, applicable level and release route. Recheck before pushing or merging. Stop the release if the standard is unavailable or conflicts with local instructions.

**Start with public evidence. Finish every independent part of the issue. Flag only the specific decision, permission or missing source that the Town must provide.** An agent with a checkout and public internet access can begin a survey without access to staff systems.

[Inventory and assignments](docs/inventory.md) · [Publication and migration rules](docs/plan.md) · [Open requests for the owner](https://github.com/Town-of-Provincetown/data-catalog/issues?q=is%3Aissue%20is%3Aopen%20label%3Aneeds-owner-input)

## Pick up one assignment

1. Read the [README](README.md), your issue, its comments, linked work and GitHub **Blocked by** relationships. Check for another worker or open PR. Start a dedicated `catalog/<issue>-<short-name>` branch from freshly fetched `origin/production`. Use one issue per branch and PR. Never push directly to `production`. Keep changes in the assigned paths.
2. **V1** inventories, standardizes and publishes reusable data. For a tool survey, write only under `inventory/<key>/` and `products/<key>/` as assigned. Treat consumers, staff projects and original deliveries as read-only. The release owner handles the combined index and [V1 publication](https://github.com/Town-of-Provincetown/data-catalog/issues/37).
3. **V2** starts after V1 is published and [the baseline is pinned](https://github.com/Town-of-Provincetown/data-catalog/issues/38). Follow the consumer repository's instructions. Compare the same place, time, release and permissions before and after. Test rollback and offline use where applicable.
4. Respect unresolved dependencies. Work on independent research and tests where the milestone permits. Route shared file changes to the named integration owner. Link a missing consumer to [the census](https://github.com/Town-of-Provincetown/data-catalog/issues/2) and conflicting editions to [reconciliation](https://github.com/Town-of-Provincetown/data-catalog/issues/36).

## Find and verify public inputs

Follow the [v1 schemas and path rules](docs/standards/README.md). Keep one owner per logical ID. Add an immutable edition when bytes or meaning change, pin parent and consumer reads, and retain the previous edition for rollback. Leave the combined index to the release owner.

- Search existing catalog records, paired tickets and release manifests first. Reuse existing IDs. Inspect public source code, data builders, manifests and deployed bundles in the [Town repositories](https://github.com/Town-of-Provincetown). Trace each field back to its publisher. Record the revision actually inspected.
- Check the originating agency's public download, API, metadata and license. Start with [MassGIS](https://www.mass.gov/orgs/massgis-bureau-of-geographic-information), [USGS](https://www.usgs.gov/programs/national-geospatial-program/the-national-map), [Census](https://www.census.gov/geographies/mapping-files/time-series/geo/tiger-line-file.html), [NOAA tides](https://tidesandcurrents.noaa.gov/), [NOAA water forecasts](https://water.noaa.gov/) or [NOAA charts](https://nauticalcharts.noaa.gov/) as appropriate. Prefer documented public endpoints that work without credentials.
- If a link fails, check provider documentation, public archives and previously published manifests. Distinguish a temporary outage or local network restriction from a missing dataset. Record what you tried. A public alternative with a different vintage, datum, resolution or coverage gets its own identity and limitations.
- Document provenance, rights, units, coordinate and time references, quality limits and transformations using the [publication guide](docs/plan.md). Verify a representative sample. Record checksums for fixed artifacts and freshness rules for feeds. Keep observations, predictions, forecasts, derived results and simulations distinguishable.
- If the exact source is unavailable, still deliver the verified inventory, field mapping, acquisition recipe, tests and any permitted sample you can support. Mark unverified fields and unrun checks explicitly. Use labeled synthetic fixtures to test code only. Never claim to have inspected a file based on a catalog entry or substitute another source silently.

## Protect originals and private information

Public access alone does not grant redistribution rights. Use a provider reference and tested retrieval instructions when copying is restricted. Keep large survey and imagery files out of Git. If storage is undecided, prepare the manifest and reproducible build locally.

Use the staff GIS register and authorized library copies when available. Preserve source deliveries, working variants and superseded editions separately. If two rasters share a filename, compare hashes and lineage before selecting an edition. Never change project bindings in V1.

Keep internal paths, private links, personal records, operational locations, credentials and unapproved data out of public files, issues, logs and screenshots. Do not request passwords, tokens, production database access or a whole private library. Ask for the smallest safe input, such as a checksum, redacted sample, edition choice or confirmation of permitted use.

## Flag an owner request

Check the [owner queue](https://github.com/Town-of-Provincetown/data-catalog/issues?q=is%3Aissue%20is%3Aopen%20label%3Aneeds-owner-input) first. If the same question is open, link to it and identify which acceptance check depends on it. Routine implementation choices and ordinary dependencies between agents do not need the owner's attention.

When owner input is necessary, apply `needs-owner-input` to the existing catalog issue and add or update one concise, public-safe comment. Preserve its milestone and other labels. Use this format.

> **Owner input needed — [one specific question or action]**
>
> - **Verified so far** — Public sources checked, what they establish and what remains unknown.
> - **Affected work** — Dataset ID, edition and exact check that cannot pass yet.
> - **Smallest next step** — Decision or evidence needed, recommended option if justified, and whether to reply privately.
> - **Continuing now** — Independent work underway and what will be rechecked after the answer.

If the details are sensitive, keep the public request generic and give the owner the specifics privately. If you cannot write to GitHub, include the issue link and ready-to-post request in your handoff. Do not claim it was posted.

Continue unrelated work. Keep unmet checks open. When the answer arrives, verify it, record the safe outcome and remove the label only when all owner requests on that issue are resolved.

## Test, review and merge

1. Run [the clean-checkout checks](scripts/catalog/README.md) with `python -m scripts.catalog`, then the tests in the assignment. Review the coverage diff and generated summary outside the checkout. Verify external data and sample results separately. CI cannot certify licensing, ownership, present conditions or completeness of the inventory.
2. Open a PR against `production`. Link the issue and include public evidence, inspected revisions, commands, results, unverified checks, exclusions and any open owner requests. Use a draft and leave the issue open while an acceptance check or prerequisite is unresolved. Use a closing keyword only for completed work.
3. Follow the [review policy](docs/governance.md). Obtain a human decision for new authority, licensing, access, redistribution, datum or release policy. Record shared decisions in a separate policy or registry PR. Never self-approve, bypass protection, suppress a check, change a required check name or treat a green build as permission to release.
4. Update the PR from `production`, resolve review threads and pass all five catalog checks. Follow the review requirements GitHub enforces on the PR. A reviewer request alone does not block a merge. For an authorized, ready PR, use squash auto-merge when available or merge normally after the checks pass. Fix failures on the same branch. Keep the PR open and explain any remaining blocker.
5. Verify the merged revision on `production`. Link the PR and test evidence in the handoff. Keep release tags, deployment and V2 consumer edits with the designated owners.
