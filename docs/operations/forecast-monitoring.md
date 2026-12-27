# V3 Operational Forecast Monitoring and Outage Runbook (`#123`)

This runbook documents monitoring schedules, freshness limits, alert ownership, manual reruns, rollback steps, and recovery for the 15 operational feeds behind Harbormaster Forecast.

## Monitoring Cadence and Limits

Railway runs the [three catalog jobs](../../deploy/railway/catalog/README.md) and saves private candidates for review. The policy file [`forecast/monitoring_policy.json`](../../forecast/monitoring_policy.json) governs all 15 feeds on a 15-minute schedule (`scheduler_interval_seconds = 900`). The overdue threshold is 30 minutes (`2 * 900s`).

| Feed ID | Data Kind | Publication Delay | Max Age Limit | Rate Limit / Retries | Affected Consumers |
| --- | --- | ---: | ---: | --- | --- |
| `water.observed` | `observation` | 6 min | 20 min (`1200s`) | 1.0 s / 3 tries | `water`, `harbormaster-forecast` |
| `water.forecast` | `forecast` | 30 min | 6 hours (`21600s`) | 1.0 s / 3 tries | `water`, `harbormaster-forecast` |
| `water.astronomical` | `astronomical` | 0 s | 24 hours (`86400s`) | 0.5 s / 3 tries | `water`, `harbormaster-forecast` |
| `wind.observed` | `observation` | 10 min | 90 min (`5400s`) | 0.5 s / 3 tries | `wind`, `weather`, `harbormaster-forecast` |
| `forecast.wind.gfs` | `forecast` | 4h 15m | 13 hours (`46800s`) | 0.25 s / 4 tries | `wind`, `weather`, `harbormaster-forecast` |
| `forecast.wind.hrrr` | `forecast` | 2h 15m | 10 hours (`36000s`) | 0.25 s / 4 tries | `wind`, `weather`, `harbormaster-forecast` |
| `forecast.wind.ecmwf-ifs` | `forecast` | 6h 00m | 14 hours (`50400s`) | 0.5 s / 3 tries | `wind`, `weather`, `harbormaster-forecast` |
| `forecast.wind.dwd-icon` | `forecast` | 4h 30m | 13 hours (`46800s`) | 0.1 s / 5 tries | `wind`, `weather`, `harbormaster-forecast` |
| `forecast.waves.gfswave` | `forecast` | 4h 30m | 13 hours (`46800s`) | 0.25 s / 4 tries | `water`, `weather`, `harbormaster-forecast` |
| `forecast.waves.ecmwf-wam` | `forecast` | 6h 00m | 14 hours (`50400s`) | 0.5 s / 3 tries | `water`, `weather`, `harbormaster-forecast` |
| `forecast.waves.dwd-gwam` | `forecast` | 5h 00m | 18 hours (`64800s`) | 0.1 s / 5 tries | `water`, `weather`, `harbormaster-forecast` |
| `forecast.pressure.gfs` | `forecast` | 4h 15m | 13 hours (`46800s`) | 0.25 s / 4 tries | `weather`, `water`, `harbormaster-forecast` |
| `forecast.pressure.hrrr` | `forecast` | 2h 15m | 10 hours (`36000s`) | 0.25 s / 4 tries | `weather`, `water`, `harbormaster-forecast` |
| `forecast.pressure.ecmwf-ifs` | `forecast` | 6h 00m | 14 hours (`50400s`) | 0.5 s / 3 tries | `weather`, `water`, `harbormaster-forecast` |
| `forecast.pressure.dwd-icon` | `forecast` | 4h 30m | 13 hours (`46800s`) | 0.1 s / 5 tries | `weather`, `water`, `harbormaster-forecast` |

Notes:
- `water.observed` and `water.forecast` share one NOAA PVHM3 `stageflow` JSON endpoint. The monitor parses one response and evaluates both deadlines independently.
- Maximum allowed future clock skew is 300 seconds (`+5 min`). Values further in the future are rejected as `missing_data`.
- Simulations (`synthetic: true` or `data_kind: "simulation"`) are always rejected from operational status and live UI panels.

## Status Definitions

- **`fresh`**: Response and bundle checksums pass, required fields are non-empty, clock skew passes, and age is within `max_age_seconds`.
- **`stale`**: Provider returned HTTP 200 (or valid archive) with valid structure, but timestamp exceeds `max_age_seconds` or `expires_at`.
- **`provider_failure`**: Upstream returned HTTP error, timeout, or active `--simulate-outage`. Retains last good metadata (`retained_last_good: true`), original `source_time`, original `last_success`, and explicit `expires_at`. Never fabricates live timestamps and never substitutes another model.
- **`missing_data`**: HTTP 200 payload is empty, truncated, corrupted, missing required fields, exceeds `+300s` clock skew, or fails checksum verification.
- **`overdue`**: Health snapshot (`generated_at`) or retained feed check (`last_attempt`) is older than twice its check interval.

## Alert Ownership and Escalation

1. **Primary owner:** Town of Provincetown Harbormaster Office (`@provincetown-harbormaster`). Inspect operational banners before morning port advisories.
2. **Secondary owner:** Town GIS / Catalog Maintainer (`@petergene`). Diagnose ingestion failures, upstream format shifts, or mirror failover issues.
3. **Escalation trigger:** Escalate if any `water.*` or primary CONUS wind feed remains `provider_failure`, `missing_data`, or `overdue` across two consecutive 15-minute checks (`30 min`), or if any model expires without replacement.

## Manual Reruns, Drills, and Recovery

### Run a local or CI monitor check

```bash
python -B -m forecast.cli monitor --output browser/data/operational-health.json
```

Target a single feed or trigger an outage drill (`simulated_outage: true`):

```bash
python -B -m forecast.cli monitor --feed forecast.wind.gfs --simulate-outage forecast.wind.gfs --output /tmp/drill-health.json
```

Use the [Railway runbook](../../deploy/railway/catalog/README.md) to rerun a scheduled check or refresh. The manual GitHub workflows (`forecast-monitor.yml`, `forecast-refresh.yml`, `catalog-health.yml`) upload isolated candidate artifacts only and never deploy GitHub Pages; only `.github/workflows/catalog-pages.yml` publishes to GitHub Pages. The outage drill below produces a candidate artifact marked `simulated_outage: true` that release validation refuses to publish.

```bash
gh workflow run forecast-monitor.yml -f simulate_outage=forecast.wind.gfs
```

### Refresh an expired or delayed forecast model

```bash
python -B -m forecast.cli refresh --model gfs
```

### Roll back a bad published run

If a newly published run passes transfer but shows downstream anomalies, revert the dataset pointer immediately to the previous verified run:

```bash
python -B -m forecast.cli rollback --dataset forecast.wind.gfs --run-id 20261214T1800Z
# Or restore prior run automatically without --run-id:
python -B -m forecast.cli rollback --dataset forecast.wind.gfs
# Then re-run operational health check:
python -B -m forecast.cli monitor --output browser/data/operational-health.json
```

## Preserving Verified Forecast Cycles Across Pages Builds

Before staging a release, `.github/workflows/catalog-pages.yml` captures and verifies the live GitHub Pages root (`scripts/pages_snapshot.py`) and checks all forecast pointers, checksums, manifests, and subsets (`scripts/release_catalog.py`).

- **Pinned forecast releases (`forecast/release-candidate.json`)**: `scripts/forecast_candidate.py apply` verifies the immutable refresh run ID, commit SHA, artifact ID, SHA-256 digest, non-outage health report, and strict live expiry before substituting the new cycles into `browser/data/`.
- **Routine catalog or code deployments**: when `forecast/release-candidate.json` is absent, `scripts/catalog-pages.sh` preserves any newer verified live forecast cycles (and newer non-outage `operational-health.json`) from the captured `prior` snapshot via `forecast.snapshot.restore` and verifies structural integrity, non-dropped datasets, monotonic `current_run`, and run immutability with `scripts/release_catalog.py --allow-expired-baseline`.
- **Stale-writer and rollback protection**: `forecast/publisher.py` refuses older `run_id` values and preserves existing verified cycle bytes untouched, while `catalog-pages.yml` verifies live `/staging/` before production deployment and automatically tags `production-hold` and restores the verified preview snapshot if post-guard deployment or live verification fails.
- After normal production retries, allow up to 20 minutes in total for the health report, publication marker and forecast pointers (index, dataset latest, spatial latest). GitHub Pages ignores query strings and can keep an old copy for 10 minutes at each of two cache layers. `PAGES_SETTLE_SECONDS` sets the limit. A restore after a failed release gets the same wait. Every outstanding file must match its own verified preview bytes. Immutable files and unknown responses never qualify. Check the production marker each time and reverify the whole package on convergence. Compare logged SHA-256 values against both release directories before attributing a failure to propagation. Never accept the previous report as current.

## V4 Observation Feeds (`#145`)

Environmental observation collectors (`water.observed-usgs-macmillan` and `weather.observed-harbor`) are monitored via persisted collector health events under [`observations/monitoring_policy.json`](../../observations/monitoring_policy.json) and documented in [`docs/operations/observations-monitoring.md`](./observations-monitoring.md).


## V6 rolling model release (#234)

The release owner can enable a model-only path in **Catalog Pages**. The hourly Railway producer stays private. Only the Pages workflow can stage and publish the public model subsets. The existing pinned artifact path keeps its all-feed gate.

1. After review and normal production rollout, use the dedicated Railway read-only key for the private catalog candidate bucket. It permits reading and listing the entire bucket, including catalog health. Keep unrelated data out of this bucket. The importer reads only `forecasts.zip` and `operational-health.json`. Restrict the GitHub `catalog-publisher` environment to the production branch and configure its environment secrets `FORECAST_READ_KEY_ID`, `FORECAST_READ_SECRET`, `FORECAST_REGION`, `FORECAST_ENDPOINT` (HTTPS) and `FORECAST_BUCKET`. Do not reuse the producer's write credentials. If scoped read access is unavailable, leave the switch off.
2. Set the repository variable `FORECAST_PUBLICATION=enabled` to allow releases requested by the [Railway forecast publisher](../../deploy/railway/forecast-publisher/README.md) and the manual `rolling` option on production. The timer checks at :52 after the :35 producer and :45 monitor, with catch-up opportunities at :07 and :22. Disable by clearing the variable and canceling any pending rolling runs. A production hold or active release pin blocks rolling updates. The public revision must already match production.
3. The job clones the verified public root and imports only reachable model files and the validated public health report. It strips diagnostic text. All 11 models must be fresh, paired where applicable, checksum-verified and consistent with the report. The four independent feeds retain their health status. A stale station stays unavailable to consumers. The check skips deployment when no model advances.
4. Inspect the staged index, health, expiry and digest. Each changed package passes through the existing `catalog-production` job. It runs automatically unless the environment has required reviewers. The guard and confirmation recheck model expiry and the 30-minute monitor window. Reject a pending stale package and rerun against a new monitor report. Never extend timestamps by hand.
5. For two successive releases record UTC, workflow ID, digest, approved run IDs and the signed-out [model page](https://town-of-provincetown.github.io/tools/harbormaster-forecast/models.html) count. Compare each public pointer with its manifest and harbor checksum. Check independent station expiry. The three spatial map packs advance separately under #236.

A post-deploy failure triggers the normal hold and restoration of the prior verified root. Follow the existing Catalog Pages recovery procedure. Verify the restored public pointers and marker before clearing any hold. A hold or failed deployment is never a reason to disable freshness or integrity checks.

### Tracing an automatic update

1. Inspect the Railway `forecast-publisher` cron history. The worker compares the 11 model run times in the private health report with the public index. It skips unchanged data, a production hold or active Pages runs. An overdue report, incomplete pair or stale model stops the check.
2. Match the logged `workflow_run_id` to the **Catalog Pages** `workflow_dispatch` event, approved digest and public `publication.txt` marker. Verify all 11 public pointers, manifests, checksums and the signed-out model readings. A successful check without an advance does not count as a new release.
3. If the request failed, check the HTTP status, token validity and repository authorization. A skipped build can mean the publication switch is off. GitHub's native scheduler is no longer required. The Pages deployment and its guards remain on GitHub.
