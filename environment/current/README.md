# WeatherLink Five-Minute Current Collector & Latest Handler (`#132`)

## Modules

- `davis_client.mjs`: Server-side Davis WeatherLink v2 HTTP client exposing `getCurrent()` and `getHistoric(startIso, endIso)` with managed credentials (`WEATHERLINK_API_KEY`, `WEATHERLINK_API_SECRET`, `WEATHERLINK_STATION_ID`), strict error/URL scrubbing, 24-hour historic window enforcement, and bounded retries for HTTP 429/5xx.
- `mapper.mjs`: Normalizes Davis `/v2/current` sensor payloads into `#131`/`#138` `kind: "current"` records, preserves measurement windows and `null`s, enforces public field allowlists, and rejects synthetic inputs in `live` mode.
- `collector.mjs` & `cli.mjs`: One-shot 5-minute Railway cron job persisting validated batches via `store.putBatch()` before updating cached latest state and emitting `#123`/`#145` health events.
- `handler.mjs`: Read-only `getLatestReading()` computing age at read time from Town storage (zero Davis API requests on reads).

## Health Thresholds, Retries, and Rollback

- **Poll cadence:** Every `300s` (`*/5 * * * *` UTC).
- **Expiry (`max_age_seconds`):** `900s` (15 minutes from `observed_at`). Repeated reads or stale HTTP 200 polls never renew expiry.
- **Clock skew limit:** `+300s` future timestamps rejected as `missing_data`.
- **Rollback:** Disable `weatherlink-current` cron or set `OBS_ENABLE_WEATHERLINK=false` without removing stored history or altering KPVC METAR (`wind.observed`).

## Live runs

`cli.mjs` and `../archive/cli.mjs` store readings in PostgreSQL through `OBS_DB_WRITE_URL`. They stop with an error when it is not set. Install the driver with `npm ci --prefix environment`. Follow the [activation steps](../../docs/operations/observations-railway.md#6-weatherlink-live-feed).

Run `OBS_TEST_DATABASE_URL=<migrated scratch database> node --test environment/archive/test_pg.mjs` to test the workers against a real database.
