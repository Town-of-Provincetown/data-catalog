# USGS Daily Observed Summaries Guide (`#151`)

[`observations/providers/usgs/summaries.py`](../../../observations/providers/usgs/summaries.py) derives daily calendar-day extrema and observed range for MacMillan Pier (`USGS-420259070105600`) in native `ft` `NAVD88`. Results strictly represent **discrete observed sensor highs/lows**, never astronomical tide predictions, coastal forecasts, or NOAA MLLW flood thresholds.

## Methodology & Withholding Rules

- **Calendar Day Partition (`America/New_York`):** Each date spans half-open `[00:00 America/New_York, next 00:00 America/New_York)` converted to UTC (`23h` on Spring Forward, `24h` standard, `25h` on Fall Back).
- **Extrema, Ties & Units:** Computes `max_ft_navd88`, `min_ft_navd88`, earliest UTC timestamps (`max_observed_at_utc`, `min_observed_at_utc`), full `max_ties_utc` / `min_ties_utc` lists, and `observed_range_ft` (`max - min`) using native `ft` `NAVD88` without datum translation.
- **Cadence & Transition Math:** Uses historical 15-minute expectation (`900` s -> `96`/24h, `92`/23h, `100`/25h) up to `2026-10-27T14:30:00Z`, 6-minute expectation (`360` s -> `240`/24h, `230`/23h, `250`/25h) from `2026-10-27T19:06:00Z`, and split segment math across `2026-10-27`.
- **Withholding Policy (`withhold_min_coverage = 0.50`):** When `observed_count == 0` or `coverage_ratio < 0.50`, extrema and range are set to `null`, `withheld = true`, `quality = "withheld"`, and `withheld_reason` explains the gap ratio so sparse days never pose as representative daily peaks.
- **Revisions & Provisional Flags:** Aggregates only the latest accepted, non-withdrawn revision per UTC timestamp, flags `includes_provisional = true` / `quality = "provisional"` whenever any sample in the day is Provisional, pins `calculation_version` (`usgs-daily-v1`) and `parent_edition` (`history_edition`), and rebuilds affected Eastern dates whenever `#148` writes to `obs_summary_invalidation`.

## Commands & Example Query (`#152` Handoff)

```bash
# Rebuild pending invalidated dates (Railway nightly cron target)
python -B -m observations.providers.usgs.summaries --dsn "$OBS_DB_WRITE_URL" --history-edition 2026-12-15.2 --rebuild

# Rebuild a specific Eastern date range reproducibly
python -B -m observations.providers.usgs.summaries --dsn "$OBS_DB_WRITE_URL" --history-edition 2026-12-15.2 --start-date 2018-01-02 --end-date 2018-01-07
```

**Example `#144` API Query (registered in `#152`):**
`GET /v1/environment/stations/usgs-macmillan/summaries?period_kind=daily&period_label_eastern=2026-11-01`
