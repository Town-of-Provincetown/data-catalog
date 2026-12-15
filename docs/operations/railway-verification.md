# V4 Observations Isolated Railway & PostgreSQL Verification (`#147`)

This record verifies the integrated V4 observations runtime composition (`observations/runtime/`) connecting `#139` Docker/job wrappers (`deploy/railway/observations/`), `#143` PostgreSQL schema/migrations/backup (`observations/storage/`), `#144` HTTP read API (`observations/api/`), and `#145` monitoring (`observations/monitoring_policy.json`, `forecast/monitor.py`) against labeled fixture data in an isolated nonproduction environment prior to any live provider release.

## Verified Revision, Railway Workspace State & Nonproduction Authorization Gate

- **Verified catalog baseline:** `bcfec9b` plus `#147` composition under `observations/runtime/` and `tests/observations/integration/test_railway_integration.py`.
- **Docker image build & container smoke check:** Built `deploy/railway/observations/Dockerfile.api` (`python:3.12-slim` + pinned wheels `jsonschema==4.26.0`, `psycopg[binary]==3.3.10`, `referencing==0.37.0`, `rfc3339-validator==0.1.4`) and verified HTTP `200` on `/healthz` (`{"version": 1, "status": "ok", "service": "observations-api"}`) and `/v1/environment/stations`.
- **Railway workspace check & authorization gate:** Read-only inspection of the Town Railway workspace confirms the `data-catalog` project currently contains only an empty `production` environment with `0` deployed services; existing Town projects (`lex`, `digital-twin`, `pierkeeper`) were untouched. Creating a dedicated nonproduction staging environment and provisioning managed PostgreSQL, always-on API, and scheduled cron services requires release-owner cost and access authorization before activation.

## Deployment Order, Health Checks, Ownership & Cost Assumptions

1. **Managed PostgreSQL 16 service** — initialized with isolated roles (`obs_migrate` DDL owner, `obs_write` worker writer, `obs_read` read-only API role) via `observations/storage/cli.py migrate`.
2. **`observations-api` service** (`deploy/railway/observations/Dockerfile.api`) — binds `$PORT`, connects only with `OBS_DB_READ_URL`, runs read-only HTTP endpoints (`/healthz` liveness, `/readyz` PostgreSQL readiness probe, `/v1/environment/*`).
3. **Scheduled cron worker services** (`deploy/railway/observations/job_runner.py`):
   - `usgs-current` (`*/10 * * * *`, gated by `OBS_ENABLE_USGS`)
   - `usgs-reconcile` (`20 3 * * *`, gated by `OBS_ENABLE_USGS`)
   - `weatherlink-current` (`*/5 * * * *`, gated by `OBS_ENABLE_WEATHERLINK=false` by default)
   - `weatherlink-archive` (`15 * * * *`, gated by `OBS_ENABLE_WEATHERLINK=false` by default)
   - `summaries-nightly` (`30 5 * * *`, rebuilds `obs_summary_invalidation`)
4. **Monitoring & backups** — `#145` evaluates persisted `obs_health_events` every 5 minutes without hitting providers; automated daily `pg_dump --format=custom` backups stored in private Town-controlled object storage with periodic `pg_restore` parity verification.

| Responsibility | Primary Owner | Escalation Contact |
| --- | --- | --- |
| Source policy, approvals, activation | Town of Provincetown Harbormaster (`@provincetown-harbormaster`) | Catalog maintainer (`@petergene`) |
| Schema migrations, backups, runtime config | Catalog maintainer (`@petergene`) | Harbormaster operations |

- **Estimated Railway runtime cost (USGS-first activation):** ~\$10–\$20/month under usage-based billing (PostgreSQL 16 small volume < 1 GiB for 12-year archive + ~350 MiB growth/5 yr; 1 light API container at low steady traffic; short-lived cron worker executions < 2s per 10-minute poll).

## Measured Isolated Suite Results & Resilience Timings (PostgreSQL 16)

| Verification Check | Observed Result & Measured Timing |
| --- | --- |
| **Migrations & isolated DB reset (`apply_migrations`)** | `312.89 ms` (both `001_init` and `002_roles_and_access` clean) |
| **Scheduled fixture worker run + `#145` health emit** | `108.84 ms` (USGS `0.0` / `-0.25` synthetic; WeatherLink disabled via `OBS_ENABLE_WEATHERLINK=false`) |
| **Bounded history import, correction & invalidation rebuild** | `330.18 ms` (20 hourly synthetic rows + correction revision -> `obs_summary_invalidation` rebuilt `2026-12-14`) |
| **Concurrent threaded API reads (`/latest`, `/history`)** | `231.79 ms` across 4 concurrent worker threads (`100%` HTTP `200`) |
| **Persisted `#145` health evaluation (0 upstream calls)** | `23.76 ms` |
| **`pg_dump --format=custom` backup (`28,311` bytes)** | `173.27 ms` |
| **`pg_restore` + full stats/range/coverage parity (`obs_restore_test`)** | `525.00 ms` (`parity_ok: true`, `22` accepted rows, `23` total revisions, `3` summaries matched) |
| **End-to-end runtime verification suite total** | `2,421.80 ms` |
| **Failure-mode drills verified** | Retry after transient error (`2` attempts); 30-min missed schedule catch-up (`2` windows); transactional failed migration SQL rolled back leaving `0` partial tables; `25`-min expired read stays `stale` without extending `expires_at`; concurrent writer blocked by `obs_locks`; process restart recovers checkpoints & rows; fixture guardrails block production DB names & `browser/data/` or `releases/v1/` writes |

## Source Kill Switches & Non-Destructive Rollback

- **Source Kill Switches:** Set `OBS_ENABLE_USGS=false` or `OBS_ENABLE_WEATHERLINK=false` on Railway worker/API environments to halt collection or route exposure independently without database downtime.
- **API Rollback Without Data Loss:** Reverting station service editions back to candidate metadata mode (`stack.rollback_api_to_candidate()` or withdrawing the supplement) returns HTTP `403 candidate_metadata_only` on data endpoints while preserving `100%` of stored PostgreSQL rows (`22` accepted rows preserved intact after rollback verification).
- **Release & Activation Guardrail:** Enabling live production ingestion or promoting candidate records remains gated on release-owner approval (`#152` for USGS, `#135` + Davis API credentials for WeatherLink).
