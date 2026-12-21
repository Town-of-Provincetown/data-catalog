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

## Remaining release work

- Confirm the public location and storage retention policy with the release owner. A distributed publisher needs a conditional pointer write against the previous version, or a single protected Pages release carrying the index and packs together.
- If using Pages, extend capture, preservation and rollback to include both spatial editions. Current snapshot handling for forecast subsets alone does not preserve these extra files.
- Verify two actual advancing public cycles, signed-out browser reads, expiry, partial outages and rollback without a Tools deployment. The local archived fixture demonstrates data parity only.
