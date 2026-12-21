# Forecast publication timer

The single-replica Railway service `forecast-publisher` runs at `7,22,52 * * * *` UTC with restart policy NEVER. The primary opportunity follows the :35 producer and :45 monitor. Later checks catch up after a slow provider, hold or busy release. Each invocation stops after three minutes at most. No public endpoint or volume is needed.

The service reads only the operational monitor via the candidate bucket's read-only credentials. Configure `AWS_ACCESS_KEY_ID` and `AWS_SECRET_ACCESS_KEY` from the bucket's READ_ONLY references, plus `AWS_DEFAULT_REGION`, `AWS_ENDPOINT_URL_S3`, `CATALOG_BUCKET` and `AWS_EC2_METADATA_DISABLED=true`. Keep `FORECAST_DISPATCH_TOKEN` exclusive to this service. Use a fine-grained GitHub token restricted to this repository with Actions read/write and mandatory Metadata read. That permission can manage other Actions runs in the repository. The worker only reads recent runs and requests the fixed Catalog Pages workflow on production with rolling enabled. Rotate the token before expiry, test with `--dry-run` and verify the next scheduled receipt.

## Deploy a reviewed revision

From the repository root, use a new temporary directory and the existing project. Configure the cron, variables and Dockerfile before deployment. The upload must contain only the files selected by the packaging script.

```sh
revision="$(git rev-parse origin/production)"
bundle="$(mktemp -d)/publisher"
bash deploy/railway/forecast-publisher/package.sh "$revision" "$bundle"
railway up "$bundle" --path-as-root --project data-catalog --environment production --service forecast-publisher --detach --message "Forecast timer $revision"
```

The service has no Pages token or repository write access to code. Check the Railway cron history and match the logged workflow ID to a downstream Pages run and public marker. A failed POST can have reached GitHub. Do not retry it blindly. A later tick compares the public index and active runs again. Pause by clearing the Railway schedule. The GitHub release switch and production hold still block publication. Restore the prior verified service image to roll back the timer.
