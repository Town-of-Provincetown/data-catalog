# WeatherLink Derived Summary Operations (`#134`)

## Schedule & Handler Handoff (`#135`)

- **Handler (`getWeatherSummaries`):** Read-only ES module querying `store.range({ kind: "archive" })` across paginated cursors with zero Davis upstream calls.
- **Nightly Rebuild & Post-Correction Trigger (`recomputeAffectedPeriods`):** Runs nightly at `05:30 UTC` (`cli.mjs`) and immediately after `#133` hourly archive corrections via `affected_ranges`, updating affected hourly, daily (`YYYY-MM-DD`), and monthly (`YYYY-MM`) summaries in `America/New_York` calendar boundaries while preserving 23-hour spring-forward days, 25-hour fall-back days, and both repeated `01:00 EDT/EST` hours.
- **Calculation Pinning:** Pinned to `parent_edition: "weather.history-harbor@2026-12-15.1"` and `calculation_version: "weatherlink-summary-v1.0.0"`; inputs track `min_revision`, `max_revision`, and `latest_revised_at`.

## Example Query (Station Summaries)

```json
{
  "station": "harbor-weather",
  "period_kind": "daily",
  "period": "2026-01-15"
}
```

Returned fields distinguish `calm` (wind speed 0, null direction), `zero` (0 rain with valid sensors), `partial` (incomplete intervals or missing sub-fields such as gusts), `unknown` (no samples), and `withheld` (below coverage threshold), keeping `weather.summary-harbor` strictly separate from raw observations and snapshots.

## Authorized Live Comparison Procedure (`#135`)

1. Wait for Davis WeatherLink v2 credentials and `#133` historic import for a complete `America/New_York` calendar day.
2. Export that day's archive rows from PostgreSQL and independently compute vector-mean wind direction, weighted speed, peak gust time, min pressure, min/max temperature, and interval rain total.
3. Run `node environment/summaries/cli.mjs` against the imported PostgreSQL window and verify zero discrepancy against WeatherLink dashboard daily totals (remembering dashboard displays `America/New_York` calendar days while storage keys use UTC `(start, end]`).
