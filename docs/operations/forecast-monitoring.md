# V3 Operational Forecast Monitoring and Outage Runbook (`#123`)

This runbook documents monitoring schedules, freshness limits, alert ownership, manual reruns, rollback steps, and recovery for the 15 operational feeds behind Harbormaster Forecast.

## Monitoring Cadence and Limits

The policy file [`forecast/monitoring_policy.json`](../../forecast/monitoring_policy.json) governs all 15 feeds on a 15-minute schedule (`scheduler_interval_seconds = 900`). The overdue threshold is 30 minutes (`2 * 900s`).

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

Or run the scheduled GitHub Actions workflow manually:

```bash
gh workflow run forecast-monitor.yml
gh workflow run forecast-monitor.yml -f simulate_outage=forecast.wind.gfs
```

### Refresh an expired or delayed forecast model

```bash
python -B -m forecast.cli refresh --model gfs
# Or via GitHub Actions:
gh workflow run forecast-refresh.yml -f model=gfs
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

## Keeping forecasts across Pages builds

Every Pages publisher restores the last successful production refresh before it builds or checks feeds. The refresh job validates the pinned reference samples first, then validates the new model files against their manifests and checksums. The `forecast-snapshot` artifact contains the current runs, the rollback runs listed in each pointer, and operational health. The monitor publishes a separate `published-forecast-health` artifact. Simulated outages never replace it.

The first deployment without a snapshot uses the checked-in bundles. Check the run log for the restored run ID. If a snapshot expires after three days, run a full refresh and verify its new timestamps before resuming publication. A corrupt snapshot stops publication. Inspect the failing checksum and recover from a verified artifact before retrying. The monitor checks every 15 minutes and the refresh job is scheduled at 35 minutes past the hour. Confirm actual executions under Actions by filtering for the schedule event.
