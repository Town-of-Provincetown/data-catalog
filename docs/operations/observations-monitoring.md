# V4 Observation Health & Monitoring Runbook (`#145`)

Extends the `#123` monitoring framework cleanly while keeping the 15 V3 feeds in [`forecast/monitoring_policy.json`](../../forecast/monitoring_policy.json) unchanged. Evaluates persisted collector health events (`obs_health_events`) rather than polling upstream providers a second time.

## Policies (`observations/monitoring_policy.json`)

| Feed ID | Poll Interval | Max Age Limit | Clock Skew | Partial Sensors | Affected Datasets |
| --- | ---: | ---: | ---: | --- | --- |
| `water.observed-usgs-macmillan` | 10 min (`600s`) | 20 min (`1200s`) | `+300s` | No | `water.{station,observed,history,summary}-usgs-macmillan` |
| `weather.observed-harbor` | 5 min (`300s`) | 15 min (`900s`) | `+300s` | Yes (`outdoor`, `barometer`) | `weather.{station,observed,history,summary}-harbor` |

- **Zero Extra Provider Requests:** `forecast/monitor.py::evaluate_observation_suite` reads persisted health events produced by the scheduled collectors and never issues additional upstream requests.
- **Preview & Simulation Isolation:** Setting `is_preview=True`, `is_simulation=True`, or `synthetic=True` raises `PermissionError` before writing published health reports.
- **Restricted Telemetry Scrubbing:** Vendor device IDs (`station_id`, `did`, `lsid`, `tx_id`), staff-only diagnostics (`battery_status`, `rx_state`), DSNs, and API credentials are stripped from all public health output.

## Fault Modes & Operator Response

1. **Owners & Escalation:** Primary owner is the Town of Provincetown Harbormaster Office (`@provincetown-harbormaster`); secondary engineering/ops owner is the Town Infrastructure & Catalog Maintainer (`@petergene`). Escalate after **2 consecutive missed or failing sweeps**.
2. **Stale HTTP 200 or Expired Cache Between Sweeps:** Upstream responded HTTP 200 but the newest `observed_at` is older than `max_age_seconds` (or `now > expires_at`). Original expiry is preserved; do not fabricate or substitute NOAA MLLW or Airport METAR readings.
3. **Missed Cron Run (`overdue`) & Manual Replay:** Check Railway cron logs for `usgs-current` or `weatherlink-current`, run one bounded catch-up execution (`deploy/railway/observations/job_runner.py`), confirm `obs_health_events` records `status = 'fresh'`, and re-evaluate `evaluate_observation_suite()` to verify `warnings == 0`.
4. **Partial Sensor Failure (`partial`):** WeatherLink continues serving valid public sensors (e.g., `outdoor`) while flagging unavailable sub-sensors (e.g., `barometer`) without failing the whole station.
