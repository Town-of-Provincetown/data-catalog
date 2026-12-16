# Catalog cron jobs on Railway

Railway runs the three public-source jobs in the existing `data-catalog` project. Each worker exits after one pass and can only write private candidates. GitHub retains the checks, Pages deployment, and manual workflows. The observation collectors in [observations](../observations/) have independent deployment and approval requirements.

| Service | UTC schedule | Time limit | Private output |
| --- | --- | --- | --- |
| `forecast-monitor` | Every 15 minutes | 10 min | `operational-health.json` |
| `forecast-refresh` | Hourly at :35 | 40 min | `forecasts.zip` |
| `catalog-health` | 00:17, 06:17, 12:17 and 18:17 | 15 min | `health.json` |

## Operations

Railway skips a scheduled start if a previous execution is still active. Each job has one replica, a hard timeout, and no automatic restart loop. Check the run history and the structured logs for the saved SHA-256 digest, completion time, failed models, and feed warnings. An exited job can report stale upstream data. Investigate a missing monitor report after 30 minutes using the [forecast runbook](../../../docs/operations/forecast-monitoring.md).

Set `RAILWAY_PROJECT_ID` to the ID of the existing `data-catalog` project in the Railway dashboard. Inspect a job and optionally run it off schedule. Substitute one of the service names above. Run the monitor after a manual refresh to check the new cycles.

```bash
service=forecast-monitor
railway cron list --project "${RAILWAY_PROJECT_ID:?Set the data-catalog project ID}" --environment production --service "$service" --limit 5
railway logs --project "${RAILWAY_PROJECT_ID:?Set the data-catalog project ID}" --environment production --service "$service" --lines 12
railway cron run --project "${RAILWAY_PROJECT_ID:?Set the data-catalog project ID}" --environment production --service "$service"
```

The private `catalog-candidates` bucket holds one object per job. The first forecast run starts from the checked-in catalog. Subsequent runs verify the previous archive's SHA-256, dataset pointers, checksums and paired wind and pressure cycles. Only a newer provider cycle triggers a download. A failed model retains its previous data and expiry while other models can advance. A refresh with failures exits nonzero. Each archive retains the current cycles and up to five predecessors per dataset. Writes are conditional on the previous object's ETag.

## Review the saved data

Run from a trusted checkout with the [catalog Python environment](../../../scripts/catalog/README.md) active. For local review install the job requirements and use read-only bucket credentials if available. The CLI command below uses the selected service's variables for the child process. Keep them out of logs and files.

```bash
python -m pip install --only-binary=:all: -r deploy/railway/catalog/requirements.txt
review_dir="$(mktemp -d)"
railway run --no-local --project "${RAILWAY_PROJECT_ID:?Set the data-catalog project ID}" --environment production --service forecast-monitor -- \
  python -B -m deploy.railway.catalog.review --out "$review_dir/data"
```

The command verifies the data in a new directory outside the checkout. It stops if the health report covers different forecast cycles. Wait for the next monitor run or trigger one after refresh. Compare the health timestamps and warnings, verify every proposed cycle is current, and keep expired or missing data out of any release. The release owner controls review and Pages publication. A download grants no permission to publish. Manual GitHub workflows upload isolated candidate artifacts from their selected checkout; only `.github/workflows/catalog-pages.yml` publishes to GitHub Pages.

## Rebuild and deploy

[Railway infrastructure as code](.railway/railway.ts) records the schedules, timeouts, single replicas and bucket variable references. To compare it to Railway without changing anything, run from the repository root.

```bash
(
  cd deploy/railway/catalog
  npm ci --ignore-scripts
  railway config plan --project "${RAILWAY_PROJECT_ID:?Set the data-catalog project ID}" --environment production --detailed-exit-code
)
```

Review any differences with the release owner before applying them. Upload only the runtime dependencies from a tested commit. Each service uses the same Dockerfile and its own start command. The commands below deploy a pinned checkout, with no GitHub write token or public endpoint.

```bash
set -eo pipefail
source_dir="$(mktemp -d)"
git archive HEAD forecast scripts/health scripts/catalog/requirements.txt \
  releases/v1/index.json migrations/v2/baseline/matrix.json browser/data/forecasts \
  deploy/railway/catalog/{Dockerfile,worker.py,requirements.txt} | tar -x -C "$source_dir"
revision="$(git rev-parse HEAD)"
for service in forecast-refresh forecast-monitor catalog-health; do
  (cd "$source_dir" && railway up --project "${RAILWAY_PROJECT_ID:?Set the data-catalog project ID}" --environment production \
    --service "$service" --detach --message "Catalog jobs $revision")
done
```

Check each deployment status before the first scheduled run. To pause a job, clear its cron expression in Railway. To roll back, redeploy the previous tested worker image and confirm its schedule before resuming. Preserve the bucket. The release owner can use the existing forecast rollback command in an isolated copy of the downloaded data. Keep a single scheduler active for each job.
