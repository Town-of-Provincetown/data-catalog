# V4 Read-Only Observation API Reference (`#144`)

All public routes read exclusively from Town PostgreSQL storage through pluggable `ProviderAdapter` handlers (`observations/api/handlers.py`). Opening or refreshing any endpoint triggers **zero upstream USGS or Davis WeatherLink HTTP requests**.

## Endpoints

| Method & Path | Purpose | Cache Control |
| --- | --- | --- |
| `GET /healthz` | Process liveness probe | `no-store` |
| `GET /readyz` | PostgreSQL storage connectivity probe | `no-store` |
| `GET /v1/environment/stations` | Public & candidate station discovery list (excludes restricted stations) | `public, max-age=60` |
| `GET /v1/environment/stations/{station}` | Resolves approved dataset `latest`, `history`, `summaries`, and `exports` links (`null` for candidate metadata) | `public, max-age=60` |
| `GET /v1/environment/datasets/{dataset}` | Dataset permission and endpoint link descriptor (`403` for restricted) | `public, max-age=60` |
| `GET /v1/environment/stations/{station}/latest` | Read-time freshness (`observed_at` age, per-sensor expiry, missing `null`s) | `public, max-age=15, must-revalidate` |
| `GET /v1/environment/stations/{station}/history` | Bounded `(start, end]` UTC slice with stable `next_cursor`, `coverage`, `gaps`, `America/New_York` display label | `public, max-age=60, must-revalidate` |
| `GET /v1/environment/stations/{station}/summaries` | Derived hourly/daily/monthly summaries distinct from raw observations and forecasts | `public, max-age=120` |
| `GET /v1/environment/stations/{station}/exports` | Public CSV or JSON export (`month=YYYY-MM` or `start`/`end`) with `X-Content-SHA256` | `public, max-age=300` |
| `GET /v1/environment/water-forecast/runs` | Every NWPS forecast run that covers a UTC `start` to `end`, with the tuned level beside each step | `public, max-age=60` |
| `GET /v1/environment/water-forecast/highs` | Each high tide from `start` to `end`: tide table, observed level, and each run's miss | `public, max-age=60` |
| `GET /v1/environment/water-forecast/accuracy` | Mean miss by hours ahead since January 1, 2024, and the 30 highest tides on record | `public, max-age=600` |

The `water-forecast` routes are open only when `OBS_ENABLE_NWPS=true`. See [how runs are stored and scored](water-forecast.md).

## Example Queries

- **Station Discovery:**
  `GET /v1/environment/stations/usgs-macmillan`
- **Bounded History (`(start, end]` UTC, max 31 days, page size `1..500`):**
  `GET /v1/environment/stations/usgs-macmillan/history?start=2026-11-01T04:59:59Z&end=2026-11-01T07:00:00Z&kind=archive&limit=100`
- **Monthly CSV Export:**
  `GET /v1/environment/stations/usgs-macmillan/exports?month=2026-11&format=csv`

## Access Control, Expiry, Bounds & Structured Errors

- **Strict Permissions:** Restricted/staff-only records (`403 access_restricted`), candidate metadata records (`403 candidate_metadata_only`), and unapproved fields (`station_id`, `did`, `lsid`, `tx_id`, `battery_status`, `rx_state`) are stripped or denied even when requested directly by URL.
- **Read-Time Age Non-Renewal:** `/latest` and `/history` recompute `age_seconds` from `now - observed_at` on every read; repeated reads never extend `expires_at`.
- **Distinct Units & Datums:** USGS tide heights report native `ft` `NAVD88` cleanly separated from NOAA `ft` `MLLW`.
- **Structured Errors (`observations/schema/error.schema.json`):** Returns `{ "version": 1, "error": { "code", "message", "status", "retryable", "request_id", "details" } }` with secrets, DSNs, and local paths scrubbed; exceeds traffic budget returns `429 rate_limited` with `Retry-After`.
