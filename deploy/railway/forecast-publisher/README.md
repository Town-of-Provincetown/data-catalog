# Forecast publication timer

The single-replica Railway service `forecast-publisher` runs at `3,18,33,48,53,58 * * * *` UTC with restart policy NEVER. The primary opportunity follows the :35 producer and :45 monitor. Later checks catch up after a slow provider, hold or busy release. Each invocation stops after four minutes at most. No public endpoint or volume is needed.

The service reads only the operational monitor via the candidate bucket's read-only credentials. Configure `AWS_ACCESS_KEY_ID` and `AWS_SECRET_ACCESS_KEY` from the bucket's READ_ONLY references, plus `AWS_DEFAULT_REGION`, `AWS_ENDPOINT_URL_S3`, `CATALOG_BUCKET` and `AWS_EC2_METADATA_DISABLED=true`. Keep `FORECAST_DISPATCH_TOKEN` exclusive to this service. Use a fine-grained GitHub token restricted to this repository with Actions read/write and mandatory Metadata read. That permission can manage other Actions runs in the repository. The worker reads recent runs and requests only the protected rolling Pages workflow and the fixed Forecast delivery workflow. The latter has issue write permission inside GitHub for the designated alert thread. Railway has no issue write token. Rotate the token before expiry, test with `python -m deploy.railway.catalog.watch --probe` and verify the next scheduled receipt.

## Deploy a reviewed revision

From the repository root, use a new temporary directory and the existing project. Configure the cron, variables and Dockerfile before deployment. The upload must contain only the files selected by the packaging script.

```sh
revision="$(git rev-parse origin/production)"
bundle="$(mktemp -d)/publisher"
bash deploy/railway/forecast-publisher/package.sh "$revision" "$bundle"
railway up "$bundle" --path-as-root --project data-catalog --environment production --service forecast-publisher --detach --message "Forecast timer $revision"
```

The service has no Pages token or repository write access to code. Check the Railway cron history and match the logged workflow ID to a downstream Pages run and public marker. A failed POST can have reached GitHub. Do not retry it blindly. A later tick compares the public index and active runs again. Pause by clearing the Railway schedule. The GitHub release switch and production hold still block publication. Restore the prior verified service image to roll back the timer.

## Delivery monitor

The packaged railway.json starts the publisher every 15 minutes with extra catch-up opportunities before the hour. At :48 it allows up to a minute for the :45 health report. Check the deployed cron and image. A command override must not bypass the Dockerfile entrypoint. Dispatch runs before probing. A POST failure is never retried in the same invocation. The private log contains one publication decision, a comparison report and the alert workflow receipt.

Run the packaged worker with `--probe` for a read-only check. See the [alert runbook](../../../docs/operations/forecast-public-monitor.md) for issue delivery, the separate missed-probe check and drills. To revert, restore the last verified image and schedule. The watchdog will flag missing probes until restored.
