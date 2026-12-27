# V4 Observation API & Scheduled Workers on Railway (`#139`)

This runbook defines the Railway packaging, role-separated PostgreSQL access, UTC cron schedules, runtime bounds, cost estimates, rollback sequence, and operator approval checklist for the Town observation service. Existing GitHub Pages sites and existing Railway projects (`lex`, `digital-twin`, `pierkeeper`) remain untouched.

## 1. Service Topology & Entry Points

| Service | Config | Runtime | Entry Point | Schedule (UTC) |
| --- | --- | --- | --- | --- |
| `observations-api` | `deploy/railway/observations/railway.api.json` | Python 3.12 (`Dockerfile.api`) | `python -B -m observations.api.server` | Persistent HTTP (`GET /healthz`, `GET /readyz`, `/v1/environment/...`) |
| `usgs-current` | `deploy/railway/observations/railway.usgs-current.json` | Python 3.12 (`Dockerfile.usgs-worker`) | `python -B deploy/railway/observations/job_runner.py --job usgs-current` | `*/10 * * * *` (every 10 min) |
| `usgs-reconcile` | `deploy/railway/observations/railway.usgs-reconcile.json` | Python 3.12 (`Dockerfile.usgs-worker`) | `python -B deploy/railway/observations/job_runner.py --job usgs-reconcile` | `20 3 * * *` (daily 03:20 UTC) |
| `weatherlink-current` | `deploy/railway/observations/railway.weatherlink-current.json` | Node 22 (`Dockerfile.weatherlink-worker`) | `python3 -B deploy/railway/observations/job_runner.py --job weatherlink-current` | `*/5 * * * *` (every 5 min) |
| `weatherlink-archive` | `deploy/railway/observations/railway.weatherlink-archive.json` | Node 22 (`Dockerfile.weatherlink-worker`) | `python3 -B deploy/railway/observations/job_runner.py --job weatherlink-archive` | `15 * * * *` (hourly `:15`) |
| `summaries-nightly` | `deploy/railway/observations/railway.summaries-nightly.json` | Python 3.12 (`Dockerfile.usgs-worker`) | `python -B deploy/railway/observations/job_runner.py --job summaries-nightly` | `30 5 * * *` (daily 05:30 UTC) |

Independent one-shot backfills run on demand via `--job usgs-backfill` or `--job weatherlink-backfill` (kept outside routine cron polling).

## 2. Database Networking, Roles, and Secret Separation

- All Railway services communicate with **Railway PostgreSQL** exclusively over Railway's private network (`postgres.railway.internal:5432`).
- Separate PostgreSQL roles enforce least privilege:
  - `obs_read` (`OBS_DB_READ_URL`): `SELECT` only on public-safe views/tables — assigned to `observations-api`.
  - `obs_write` (`OBS_DB_WRITE_URL`): `SELECT`, `INSERT`, `UPDATE` on observation, checkpoint, lock, and invalidation tables — assigned to worker jobs only.
  - `obs_migrate` (`OBS_DB_MIGRATE_URL`): DDL owner used strictly during isolated migration steps — never attached to runtime API or cron services.
- Provider credentials (`WEATHERLINK_API_KEY`, `WEATHERLINK_API_SECRET`, `WEATHERLINK_STATION_ID`) are attached solely to WeatherLink workers, never to `observations-api` or USGS jobs.
- Environments (`development`, `review`, `production`) use separate Railway projects/environments and distinct database instances so nonproduction tests can never write production rows or Pages artifacts.

## 3. Schedules, Timeout Bounds, Locking, and Isolation

- `deploy/railway/observations/job_runner.py` enforces:
  - **Timeouts & Clean Exit:** Hard timeout (`OBS_JOB_TIMEOUT_SECONDS=120` default for current jobs) terminating hung runs and returning non-zero exit code with redacted JSON status.
  - **Non-Overlapping Execution:** `fcntl` / DB advisory locks prevent duplicate concurrent writers; locked runs exit cleanly without partial writes.
  - **Catch-Up & Retries:** Skipped intervals detected from `.checkpoint.json` / `obs_checkpoints` schedule bounded catch-up windows (`max_windows=12`); transient errors retry with exponential backoff.
  - **Independent Kill Switches:** `OBS_ENABLE_USGS` and `OBS_ENABLE_WEATHERLINK` isolate providers. A WeatherLink API error, timeout, or credential block leaves `usgs-current` and `usgs-reconcile` completely operational.

## 4. Logging, Redaction, Resource Bounds, and Estimated Monthly Cost

- Structured single-line JSON logs run through `redact_secrets()`, scrubbing DSN credentials, `WEATHERLINK_*` secrets, `api-signature` query parameters, and `Authorization` headers before stdout.
- **Resource Bounds & Estimated Monthly Railway Cost (Hobby/Pro usage-based baseline):**
  - `observations-api` (1 replica, 512 MB RAM, light traffic): **~$5–$8 / month**
  - `PostgreSQL 16` (~2–5 GB storage incl. 10+ years of 6-min/15-min USGS + 5-min WeatherLink + indexes + automated backups): **~$5–$10 / month**
  - Short-lived cron workers (`*/10` USGS ~4,320 runs/mo × ~5s; `*/5` WeatherLink ~8,640 runs/mo × ~5s; daily reconcile/summary): **~$2–$5 / month**
  - **Estimated total (single staging or production environment):** **~$12–$23 / month**
- **Backup Responsibilities:** Railway automated daily backups provide 30-day point-in-time recovery; Town staff/automation maintain independent monthly `pg_dump` exports in Town-controlled private storage and verify restoration quarterly (`#131`, `#142`).

## 5. Deployment Order, Smoke Test, Rollback, and Operator Approval

1. **Local Smoke Test (No Railway resources required):**
   ```bash
   python -B deploy/railway/observations/job_runner.py --job usgs-current --fixture
   python -B deploy/railway/observations/smoke_test.py
   ```
2. **Deployment Order:**
   1. Provision PostgreSQL service + separate `obs_migrate`, `obs_write`, `obs_read` roles.
   2. Run schema migrations (`#143`) using `OBS_DB_MIGRATE_URL`.
   3. Deploy `observations-api` with `OBS_DB_READ_URL` and verify `GET /healthz` and `GET /readyz`.
   4. Enable `usgs-current` / `usgs-reconcile` crons after `#148`/`#150` verification. Keep `OBS_ENABLE_WEATHERLINK=false` until `#135` live verification completes.
3. **Rollback:** Disable affected cron schedule via Railway toggle or `OBS_ENABLE_<PROVIDER>=false`, redeploy prior `observations-api` image digest without dropping database tables, and preserve stored history.
4. **Operator Approval Checklist Before Enabling Paid Production Services:**
   - Approve estimated ~$12–$23/month Railway usage on Town billing workspace.
   - Provision isolated nonproduction Railway environment first for `#147` verification.
   - Confirm `#137` production workflow/release controls and steward policy clearances (`#142` approved; `#131` pending terms & installation verification).

## 6. WeatherLink live feed

Add these services to the `data-catalog` Railway project. Build each one from this repository on `production`. Keep `OBS_ENABLE_USGS=false` to run WeatherLink alone.

| Service | Config file | Variables |
| --- | --- | --- |
| Managed PostgreSQL | none | Turn on daily backups |
| `observations-bootstrap` (one run) | none. Dockerfile `deploy/railway/observations/Dockerfile.api`, start command `python -B -m observations.storage.cli bootstrap`, restart policy `Never` | `OBS_DB_MIGRATE_URL`, `OBS_DB_READ_PASSWORD`, `OBS_DB_WRITE_PASSWORD` |
| `weatherlink-current` | `deploy/railway/observations/railway.weatherlink-current.json` | `OBS_DB_WRITE_URL`, `OBS_ENABLE_WEATHERLINK=true`, the three `WEATHERLINK_API_KEY`, `WEATHERLINK_API_SECRET` and `WEATHERLINK_STATION_ID` values |
| `weatherlink-archive` | `deploy/railway/observations/railway.weatherlink-archive.json` | The same as `weatherlink-current` |
| `observations-api` | `deploy/railway/observations/railway.api.json` | `OBS_ENV=production`, `OBS_DB_READ_URL`, `OBS_ENABLE_WEATHERLINK=true`, `OBS_ENABLE_USGS=false` |

1. Add PostgreSQL. Run `observations-bootstrap` and check its log for `"compatible_for_app_rollback": true`. Then delete the service, so that no running service holds the owner credentials. Run it again for a new migration or a password change.
2. Start `weatherlink-archive`. Its first run loads the full history from June 7, 2026 in about 200 WeatherLink requests. If a run stops, the next run continues from the last completed day.
3. Start `weatherlink-current`. It reads WeatherLink every 5 minutes. The archive uses 15-minute intervals.
4. Start `observations-api`. Check `/readyz`. The station routes return `403 candidate_metadata_only` at this point.
5. The steward sets `OBS_WEATHERLINK_SERVICE_STATUS=approved` on `observations-api` to publish the readings. `/v1/environment/stations/harbor-weather/latest`, `/history` and `/exports` then open. Summaries stay closed.

To stop publication, remove `OBS_WEATHERLINK_SERVICE_STATUS`. To stop collection, set `OBS_ENABLE_WEATHERLINK=false` on the two workers. Stored readings remain.

## 7. Water level forecast runs

Add these services to the `data-catalog` Railway project. Build each one from this repository on `production`. Both use `deploy/railway/observations/Dockerfile.usgs-worker`.

| Service | Config file | Schedule (UTC) | Variables |
| --- | --- | --- | --- |
| `nwps-current` | `deploy/railway/observations/railway.nwps-current.json` | `*/10 * * * *` | `OBS_DB_WRITE_URL`, `OBS_ENABLE_NWPS=true` |
| `nwps-reconcile` | `deploy/railway/observations/railway.nwps-reconcile.json` | `50 3 * * *` | The same as `nwps-current` |

1. Check that the latest database backup is complete.
2. Run `observations-bootstrap` to apply migration `003_water_forecast_runs`. The migration only adds tables. Then remove its owner credentials.
3. Run `nwps-reconcile` one time with `--job nwps-backfill` in its start command. It loads and scores every run since June 2017 in about 2 minutes. It is safe to run again. Then restore the start command.
4. Start `nwps-current` and `nwps-reconcile`.
5. Set `OBS_ENABLE_NWPS=true` on `observations-api`. Check that `/v1/environment/water-forecast/accuracy` returns more than 7,000 stored runs.

To stop, set `OBS_ENABLE_NWPS=false` on the three services. Stored runs remain. The previous `observations-api` image works with the new tables.
