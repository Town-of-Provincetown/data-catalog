# Publication and migration guide

V1 makes the data independently usable. V2 changes the users of that data. A successful V1 release must be possible with **zero changes to existing tools, saved projects or embeds**.

[Start with the inventory](inventory.md) · [V1 issues](https://github.com/Town-of-Provincetown/data-catalog/milestone/1) · [V2 issues](https://github.com/Town-of-Provincetown/data-catalog/milestone/2)

## Where authority lives

| Question | Source of truth | What this repository maintains |
| --- | --- | --- |
| Who issued this survey, law, observation or map? | The originating authority and preserved delivery | Publisher, edition, attribution, terms and provenance |
| Which staff edition is in use, and which project loads it? | The staff GIS register, controlled library and project owner | Approved ID, lineage and access classification. The internal crosswalk stays with staff. |
| What can another application reuse? | A versioned catalog release | One definition per logical ID, an edition manifest, distributions or service descriptors, tests and limitations |
| What did a user see? | The consumer’s pinned release, view settings and time | The consumer mapping and any provider issue, valid and retrieval times available for reproduction |
| Where are live operational writes made? | The owning application under its existing access rules | Public-safe interface metadata or an exclusion. No public copy of private state. |

## Inventory and publication

For each tool, follow a displayed value back through request, transformation, build script or local bundle to the provider. Include hard-coded constants, caches, exports and fixtures. A deployed page may differ from a default branch. Record both revisions and identify generated copies. Verify the current source again before changing anything.

Each survey owns `inventory/<key>/` and `products/<key>/` in this repository. Store the consumer's reads and outputs in the first directory. Use the second for the records, reproducible recipes, small permitted datasets and local tests that this assignment owns. The [inventory](inventory.md) gives each key one V1 issue. Shared data gets one product owner and as many referencing consumers as needed.

### Minimum record

| Field group | Required evidence |
| --- | --- |
| Identity | Stable logical ID, immutable edition, title, steward role, publisher, source key, consumers, status and successor |
| Lineage | Public citation or safe reference, parent IDs and editions, source vintage, retrieval time, transformation version, QA results and artifact checksum where applicable |
| Permissions | Access class, rights evidence, license, attribution, redistribution and cache terms, field allowlist and review status |
| Spatial definition | Native CRS, units, axes, extent, scale or resolution, geometry, vertical datum and epoch, uncertainty and nodata. Mark non-spatial items as such. |
| Time and meaning | Observation, astronomical prediction, forecast, derived result, scenario or example. Record applicable observation, run, issue, valid and retrieval times separately. |
| Distribution | Format, schema version, stable locator or build recipe, update cadence, freshness limit, last successful check, failure behavior and rollback edition |

Use stable source identifiers and a documented crosswalk for changing keys. A parcel can have several structures or addresses. Do not use names or addresses as unique keys. Distinguish the date on a legal document from the effective date of a rule.

### Select the right publication method

- **Approved static data** — Commit small reviewed files or supply immutable download references with hashes. Use GeoJSON for small web layers, GeoPackage for GIS exchange, PMTiles for map tiles, and suitable raster or columnar formats for large products. Keep large imagery and survey archives in approved storage.
- **Changing feeds** — Publish a tested provider description, request parameters, response mapping, sample and freshness policy. Retain run, station and model identity. Keep service credentials outside the public build.
- **Restricted or unresolved material** — Keep source files and locators in authorized storage. Publish only cleared metadata or an aggregate exclusion. A current entry is not proof of distribution rights. Review access before joining two otherwise public sources.
- **Local state, simulations and archives** — Register their role. Share reusable, sanitized examples under a distinct ID. Keep operational edits, historical evidence and superseded packages in their owning systems.

## GIS handling

Retain the library's existing distinction between immutable source deliveries, editable working copies, GIS projects, field packages and exports. Preserve originals and previous editions. Make changes only in new working copies. Prefer GeoPackage for staff work, use relative paths in QGIS and follow the existing `SOURCE_Theme_Vintage[_CRS][_vN]` convention. Treat print maps and Earth files as outputs. Exclude superseded packages from automatic refresh. Duplicate review does not authorize deletion.

Work locally in Massachusetts State Plane Mainland feet (EPSG:2249). Keep native metadata. Transform meter sources explicitly. Use WGS84 (EPSG:4326) for geographic interchange where appropriate. Maintain the original vertical datum and use NAVD88 for comparable local elevations where supported. Verify location, sign, units and epoch before converting tidal heights. A station-specific offset cannot be assumed elsewhere.

Store timestamps in UTC with the provider's original time basis. Render local times in America/New_York. Preserve time gaps and issue horizons. Forecast water including surge, astronomical tide and an additional hypothetical water height are three different quantities. Never present an illustrative wind field, interpolated grid or assumed water increment as a measured condition or an official determination.

## Sequencing and ownership

1. **Start V1 in parallel.** The census owner records coverage. The GIS register owner reconciles all staff entries. The standards owners define records and reference tests. Tool owners can trace inputs immediately and finalize their outputs once the definitions are ready.
2. **Resolve shared inputs.** When two teams find the same source, link the proposed IDs in their issues. The reconciliation owner records the decision. Product owners change their own files. For example, Water Level owns the NOAA station definitions, MacMillan owns derived connected-water grids, and Wind & Tide references the grids alongside its own simulated series.
3. **Publish V1.** Validate every record and dependency from a clean checkout. Test a read with no application source tree, verify rights and compare coverage against the census. Tag the approved release and publish a manifest, access instructions, checksums, change log, exclusions and rollback procedure. Missing in-scope consumers block the release.
4. **Start V2 with a pinned release.** Each consumer gets a small binding appropriate to its runtime. An offline HTML file can still embed a generated snapshot. A live gauge can still query NOAA. A QGIS project can resolve relative paths to an approved local mirror. No mandatory central server is implied.
5. **Test before switching.** Compare the same point, time, inputs, keys and permissions. Check old links, time zones, no-data behavior and unavailable providers. Run staging and offline checks where applicable. Keep the previous binding available until its owner accepts the change.
6. **Close V2 with evidence.** The migration ledger must show a verified binding for each eligible read or an explicit, justified exception. Trace every exception to an owner. Retire obsolete duplicate reads only after the last consumer has migrated.

## Parallel work rules

Claim one issue, use a dedicated branch and keep tests within the assigned scope. Link the issue from the pull request in the repository that owns the code. Follow that repository’s contributor and release rules. Use a draft or copy for staff projects. Never edit a live project in place.

Only the designated integration owner changes shared entry files, generated indexes, deployment settings or release artifacts. If another ticket needs a shared edit, describe the required interface and acceptance test in the integration issue. Do not overwrite another worker's changes. Keep private review material in its approved system and post only the outcome here.
