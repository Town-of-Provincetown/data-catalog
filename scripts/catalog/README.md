# Run the catalog checks

From the root of a clean checkout, use Python 3.12 and an environment outside the repository.

```sh
python3.12 -m venv /tmp/catalog-venv
/tmp/catalog-venv/bin/python -m pip install --only-binary=:all: -r scripts/catalog/requirements.txt
/tmp/catalog-venv/bin/python -m scripts.catalog
```

Only installing the dependencies needs a network connection. The last command runs all five checks, including fixture tests, and prints a new temporary output directory. Pass `--out /path/to/new-directory` outside the checkout to select a destination. Run one job locally by appending its short name, for example `python -m scripts.catalog integrity`.

| Job | Check |
| --- | --- |
| `catalog-schema` | Load both [v1 schemas](../../docs/standards/README.md), verify metadata and dependency manifests, match owner, ID and edition to paths. |
| `catalog-integrity` | Check unique owners, pinned dependencies, lineage, chronology, simulation labels and the SHA-256 of every local distribution. Static snapshots cannot be marked live. |
| `catalog-geospatial` | Verify EPSG codes, native horizontal units using the EPSG unit name, WGS84 bounds, GeoJSON geometry and compatible vertical metadata. Record differences requiring conversion with metadata pending review. |
| `catalog-publication` | Require rights evidence, safe distribution modes, public provider URL syntax and allowlisted columns in local data. Scan products and inventories for possible private content. Keep files there under 5 MiB and in UTF-8. |
| `catalog-build` | Recheck the entire catalog, run positive and negative fixtures and compare independent builds. Produce a sorted `index.json`, `summary.md` and `coverage.json`. |

The review index includes candidates and exclusions. This command never publishes data. The coverage diff compares manifests with the census owner's keys, falling back to the [initial inventory](../../docs/inventory.md). Missing and unexpected keys and pending editions require reconciliation before [V1 publication](https://github.com/Town-of-Provincetown/data-catalog/issues/37). Partial contributions can pass CI.

## Separate provider and human checks

For a live check, inspect the provider terms, make the documented public request and compare the returned fields, station and timestamps with the approved record. For an immutable remote download, compare the provider bytes with the recorded SHA-256 before release. Record the check time, result and any service limitations. Do this separately from pull-request CI. Never let untrusted pull requests direct a credentialed network request.

A deterministic check cannot prove a URL resolves today, verify rights, find every private detail, approve datum conversions or establish current conditions. The responsible steward verifies those before distribution. Keep credentials, private material and large originals out of the checkout.
