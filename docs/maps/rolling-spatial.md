# Rolling forecast grids (#236)

The local builder reads an approved browser tree and stages three spatial packs without changing the fixed map release. It has no credentials, remote writes or scheduler. The public release and consumer wiring still depend on #234.

## Rehearse an export

Run from the catalog checkout with the catalog Python dependencies. Use a private scratch directory on a local filesystem. The input root contains `browser/data/forecasts/index.json`, latest pointers and all referenced current and previous runs. Use a stable copy throughout the build.

```sh
output="$(mktemp -d)"
python -B -m forecast.spatial.rolling /path/to/approved-checkout "$output"
```

The CLI uses the current UTC time and rejects expired runs. For offline tests, the checked-in December 15 fixture is evaluated at its historical time. No expiry overrides are available on the command line.

```sh
python -B -m unittest discover -s tests/maps -p 'test_rolling_spatial.py'
python -B -m unittest discover -s tests/maps -p 'test_spatial_weather_pipeline.py'
node --test tests/maps/test_spatial_weather_client.mjs
```

## Reader and publication contract

Proposed public prefix: `data/forecasts/spatial/`. Serve only the following JSON files.

1. Fetch `latest.json` without caching. Its `sha256` identifies `editions/<sha256>/manifest.json`. Verify that digest before reading the manifest. The pointer also records the previous digest when available.
2. Require the exact SHA-256 of the public forecast index to match `index_sha256` and all eleven current runs to match `runs`. If they differ, retry after publication settles. Keep mismatched or expired layers unavailable.
3. Resolve each of the three allowlisted pack filenames relative to that immutable manifest. Verify the asset hash, forecast kind, expiry, model and coverage before rendering. Use the existing spatial client for temporal interpolation and null handling. Keep station observations independent.

A local file lock serializes writers. Directory rename commits a complete immutable edition before atomic pointer replacement. Reusing an identical release preserves the previous pointer. A damaged current edition or older cycle stops advancement. Keep prior editions for recovery. Restore a verified pointer together with its corresponding forecast index under the release owner's rollback process. Never display expired guidance during recovery.

## Local Pages rehearsal

Run `python -B -m unittest discover -s tests/maps -p 'test_spatial_pages.py'` from the repository root. This suite substitutes a local site for every HTTP request. It exercises model-only assembly, code-only preservation, capture, integrity failures and recovery.

The helpers in `forecast.spatial.pages` do not run in production. Use only trusted browser trees and new output paths outside the checkout.

1. First use `forecast.snapshot.restore` to reconstruct a clean browser tree with the approved forecasts. A raw archive can contain unreferenced runs and will fail assembly.
2. Call `assemble(browser, output)` for the initial edition. For later releases pass `prior=captured_site`. An unchanged index preserves both editions during a code-only release even after expiry. The consumer must still enforce expiry. A changed index requires a fresh build. The reconstructed public root excludes the old top-level staging site. Each referenced spatial edition contains only three packs and a manifest. Capture checks the pack IDs, edition, units, forecast type, model runs and view keys against the manifest and model configuration, including for the rollback edition.
3. For a spatial-enabled site use `capture(new_path)` to retain the verified previous root before replacement. This calls the standard Pages capture, fetches the two spatial editions, checks the pointer again and verifies the complete root before returning. A missing pointer is an error. Keep recovery archives separately.
4. Recover by restoring the entire verified root with its exact index and pointer. Compare the live root with the archive using `scripts.pages_snapshot.verify`. Never combine an older grid pointer with newer model subsets.

## Remaining release work

- Confirm the public location and storage retention policy with the release owner. A distributed publisher needs a conditional pointer write against the previous version, or a single protected Pages release carrying the index and packs together.
- If using Pages, wire the protected release jobs to the capture and assembly helpers after the first spatial release is approved. The current production workflow still handles only model subsets.
- Verify two actual advancing public cycles, signed-out browser reads, expiry, partial outages and rollback without a Tools deployment. The local archived fixture demonstrates data parity only.
