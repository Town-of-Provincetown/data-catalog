# Railway Deployment — V5 Map Storage & Read-Only Delivery (`#189` / `#190`)

This directory contains the Railway Infrastructure-as-Code definition (`.railway/railway.ts`), pure-stdlib container packaging (`Dockerfile`), local development stack (`docker-compose.yml`), environment variable template (`env.example`), and automated offline/live smoke test suite (`smoke_test.py`) for the Town of Provincetown V5 map storage topology and read-only HTTP Range/CORS delivery service (`maps-delivery`).

## Architecture & Partial IaC Coordination

- `deploy/railway/maps/.railway/railway.ts` declares **`export const partial = "maps";`** inside Railway project `data-catalog`.
- The partial scope isolates `Map Storage` (`map-candidates`, `map-published`, `map-restricted`) and `Map Delivery` (`maps-delivery`) so applying map infrastructure **never** modifies or removes `catalog-candidates` or scheduled forecast/monitoring services managed under `deploy/railway/catalog/`.
- Zero runtime dependency on PierKeeper or MacMillan; `maps-delivery` runs solely from `maps/storage/` and `maps/server/` using Python 3.12 stdlib (no third-party packages).

## One-Time Read-Only Credentials Prerequisite

`maps-delivery` refuses to start unless `map-published` has native read-only credentials (`READ_ONLY_ACCESS_KEY_ID` / `READ_ONLY_SECRET_ACCESS_KEY`) and **zero** `MAPS_CANDIDATES_*` or `MAPS_RESTRICTED_*` variables exist in its environment:

1. In Railway project `data-catalog` (`production`), verify the three buckets (`map-candidates`, `map-published`, `map-restricted`) exist in region `iad`.
2. Ensure read-only credentials are enabled on `map-published` (**`map-published` → Credentials → Add read-only credentials**, or Railway GraphQL `bucketCredentialsReset(..., readOnly: true)`). Never mint read-only credentials on `map-candidates` or `map-restricted`.
3. Deploy `maps-delivery` using `deploy/railway/maps/Dockerfile` (`start: python -B -m maps.server`, `healthcheckPath: /healthz`, non-root `USER 65534:65534`).

## Local Verification & Development

### 1. Offline Self-Contained Smoke Test (No Docker or Railway Credentials Needed)

Starts an authenticating `LocalS3V4Server` (with RO delivery credentials and isolated buckets) plus `MapsDeliveryHTTPServer`, uploads a ~720 KiB deterministic Provincetown PMTiles v3 fixture, and proves `/healthz`, `HEAD`, `GET`, `206`, `416`, `304`, `If-Range`, CORS, `403`, `405`, and signed-out partial-read byte savings (`>95%`, zero full-file buffering):

```bash
python3.12 -B -m deploy.railway.maps.smoke_test
```

### 2. Local Docker Compose (Loopback-Bound)

Serve a local directory of published fixtures on `http://127.0.0.1:8080` (`MAPS_LOCAL_PUBLISHED_DIR` is rejected automatically if `MAPS_ENV=production`):

```bash
MAPS_LOCAL_FIXTURES_DIR=/path/to/local-published docker compose -f deploy/railway/maps/docker-compose.yml up --build
```

### 3. Live Railway HTTPS Smoke Test

After deploying `maps-delivery` to Railway and publishing a PMTiles fixture into `map-published`, verify live HTTPS Range, CORS, and signed-out partial reads (live service URL: `https://maps-delivery-production.up.railway.app`):

```bash
python3.12 -B -W error::ResourceWarning -m deploy.railway.maps.smoke_test \
  --base-url "https://maps-delivery-production.up.railway.app" \
  --pmtiles-path "/v1/maps/editions/basemap.fixture/2026-12-16.1/provincetown.pmtiles" \
  --manifest-edition "2026-12-16.1" \
  --origin "https://town-of-provincetown.github.io"
```

## Automated Build, Monitoring, Rollback & Retention (`#192`)

- **Separate Pipeline Image (`deploy/railway/maps/Dockerfile.pipeline`):** Builds from `python:3.12-slim` with pinned binary dependencies (`deploy/railway/maps/requirements.pipeline.txt`, matching `scripts/catalog/requirements.txt`) so `maps.validate` can verify manifest schemas, EPSG CRS metadata, vertical datums, and catalog parent rights in-container while keeping `deploy/railway/maps/Dockerfile` (`maps-delivery`) 100% pure Python 3.12 stdlib.
- **Two Private Cron Services (`group("Map Automation")` in `.railway/railway.ts`):**
  - `maps-builder` (`15 4 * * *` UTC, `restartPolicyType: "NEVER"`, `MAPS_S3_UPLOAD_TIMEOUT_SECONDS=300`): holds `map-candidates` R/W + `map-published` R/W; zero `map-restricted` access; zero `RAILWAY_API_TOKEN`.
  - `maps-monitor` (`10,40 * * * *` UTC, `restartPolicyType: "NEVER"`): holds `map-published` **read-only** credentials ONLY (`${{map-published.READ_ONLY_*}}`); zero write keys, zero `map-candidates`, zero `map-restricted`, zero `RAILWAY_API_TOKEN`.
- **Manual Cron Invocation:** Trigger on demand via Railway (`railway cron run --project data-catalog --environment production --service maps-builder` or Railway GraphQL `deploymentInstanceExecutionCreate`).
- **Unified Pipeline CLI (`python3.12 -B -m maps.pipeline`):**
  ```bash
  # Stage, verify all 7 pre-publish gates, and promote atomically (local or S3)
  python3.12 -B -m maps.pipeline publish \
    --candidate-dir /data/candidates \
    --published-dir /data/published \
    --manifest /data/candidates/manifests/2026-12-16.2/manifest.json \
    --catalog-root .

  # Verified rollback enforcing all 3 Town CI/CD automatic recovery conditions
  python3.12 -B -m maps.pipeline rollback \
    --published-dir /data/published \
    --to-edition 2026-12-16.1 \
    --expected-current 2026-12-16.2

  # Retention cleanup protecting active, rollback, newest-N, and shared-asset editions
  python3.12 -B -m maps.pipeline cleanup \
    --candidate-dir /data/candidates \
    --published-dir /data/published \
    --retain 3

  # Post-publish verification, telemetry, cost projection, and alert evaluation
  python3.12 -B -m maps.pipeline verify --base-url "https://maps-delivery-production.up.railway.app"
  python3.12 -B -m maps.pipeline worker monitor
  ```

## Rollback & Runbooks

- **Service Rollback:** Re-deploy the previous known-good Docker build in Railway (`maps-delivery` → Deployments → Rollback) and verify `/healthz` returns `200 OK` plus a `Range: bytes=0-126` (`206`) check.
- **Edition Data Rollback:** Because `editions/` and `manifests/<edition>/manifest.json` are immutable, switch `manifests/current.json` back to a verified prior edition via `python3.12 -B -m maps.pipeline rollback` (enforcing all 3 Town CI/CD automatic recovery guards).
- **Runbooks:**
  - Storage topology & recovery: [docs/operations/maps-storage.md](../../../docs/operations/maps-storage.md)
  - Delivery HTTP Range & CORS service: [docs/operations/maps-delivery.md](../../../docs/operations/maps-delivery.md)
  - Automated builds, monitoring, cost reporting, alerts & rollback: [docs/operations/maps-automation.md](../../../docs/operations/maps-automation.md)
