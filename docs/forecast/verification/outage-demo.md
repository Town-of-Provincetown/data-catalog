# Simulated Outage and Recovery Drill (`#123`)

Recorded `2026-12-15T01:47:11Z` using `forecast.monitor.run_operational_monitor`.

## Three-Phase Drill Summary

| Phase | Simulated Outage | Summary Counts | `forecast.wind.gfs` | `water.observed` (PVHM3 20m limit) | `water.forecast` (PVHM3 6h limit) |
| --- | --- | --- | --- | --- | --- |
| 1. Baseline | `false` | fresh=15, warnings=0 | `fresh` (`2026-12-14T18:00:00Z`) | `fresh` | `fresh` |
| 2. Outage + Stale HTTP 200 | `true` | fresh=13, stale=1, failure=1 | `provider_failure` (`retained_last_good=True`, `expires_at=2026-12-15T07:00:00Z`) | `stale` (HTTP 200, age=1800s) | `fresh` (HTTP 200, age=7200s) |
| 3. Recovery | `false` | fresh=15, warnings=0 | `fresh` | `fresh` | `fresh` |

Notes:
- During the outage phase, `forecast.wind.gfs` kept its exact original `source_time`, `last_success`, and explicit `expires_at` without fabricating live timestamps or substituting another model.
- Both `water.observed` and `water.forecast` read the same PVHM3 `stageflow` HTTP 200 response and resolved to `stale` vs `fresh` independently.
