# Versioned Publishing, Caching, Rollback, and Operational Costs

## Versioned layout and cacheability

Published operational forecast artifacts live under `browser/data/forecasts/`:

- `index.json`: Top-level catalog listing currently active runs (`current_run`), `previous_runs`, `expires_at`, and regional metadata. Clients fetch this file with `Cache-Control: no-cache` or `no-store`.
- `latest/<dataset>.json`: Per-dataset atomic pointer updated after staging verification passes.
- `runs/<dataset>/<run_id>/manifest.json`: Immutable run manifest describing `completeness`, `valid_times`, and SHA-256 digests of every subset.
- `runs/<dataset>/<run_id>/<layer>/<region>.json`: Immutable regional subset JSON (`Cache-Control: public, max-age=31536000, immutable`).
- `runs/<dataset>/<run_id>/checksums.sha256`: Checksums covering `manifest.json` and every regional subset in that run.

## Atomic publishing and rollback

`forecast/publisher.py` prevents partial or mixed-run state:

1. `publish_run()` validates `manifest` and every regional subset against JSON Schema 2020-12, confirms `completeness.complete == true` and `completeness.mixed_runs == false`, verifies identical `run_time` across all files, and rejects any `synthetic: true` payload.
2. Files write into a temporary directory on the same filesystem, compute SHA-256 checksums, verify `checksums.sha256`, and atomically rename the directory into `runs/<dataset>/<run_id>/` before updating `latest/<dataset>.json` and `index.json`.
3. `rollback_run(root, dataset, target_run_id)` verifies every file checksum and schema inside the target prior run directory before atomically switching `latest/<dataset>.json` and `index.json` back to `target_run_id`.

## Storage, bandwidth, and GitHub Actions update costs

Subsetting GRIB2 fields server-side onto the five canonical regional grids avoids shipping full multi-gigabyte global GRIB2 runs to browsers:

| Component | Per-Run / Per-Check Measure | Notes |
| --- | --- | --- |
| Upstream GRIB2 byte-range download (GFS 0.25°, 17 steps 0..48h) | ~35–55 MB via `.idx` byte ranges | Only `UGRD/VGRD 10m`, `GUST`, `PRMSL` downloaded (not full ~500 MB/step files) |
| Upstream GRIB2 byte-range download (HRRR 3km, 19–49 steps) | ~60–110 MB via `.idx` byte ranges | Only `UGRD/VGRD 10m`, `GUST`, `MSLMA` downloaded |
| Upstream GRIB2 download (ECMWF IFS/WAM 0.25° & GFS-Wave) | ~20–45 MB per run | Byte-range `.index`/`.idx` where supported |
| Upstream GRIB2 download (DWD ICON/GWAM `.bz2`/GRIB2) | ~15–65 MB per run | Single-variable files on DWD Open Data |
| Published JSON output per dataset (all 5 regions, 0..48h) | ~90–220 KB uncompressed (~20–45 KB gzipped over HTTPS) | 537 total points across all 5 regions (`35 + 54 + 99 + 140 + 209`) |
| Total published footprint (11 operational layers, 1 active run each) | ~1.5–2.2 MB in Git / Pages artifact | Well under GitHub Pages 1 GB limit and git 5 MiB per-file limit |
| Browser bandwidth per view switch | ~15–55 KB (single `<region>.json` subset, gzipped ~5–15 KB) | Cacheable per immutable `run_id` |
| GitHub Actions monitor cadence (`*/15 * * * *`) | ~2,880 runs/month × ~45s = ~2,160 runner-min/month | Public repository Actions runners are free; artifact retention 7–30 days |
| GitHub Actions forecast refresh cadence (hourly `35 * * * *`) | ~720 runs/month × ~90s = ~1,080 runner-min/month | Skips unchanged upstream runs via run-time check |
