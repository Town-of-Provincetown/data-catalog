# Forecast publication and rollback checks (#237)

Run the probe after a refresh and after each promotion or rollback. For continuing coverage the deployment owner should schedule it every 15 minutes alongside the [private producer monitor](forecast-monitoring.md). This module performs no writes or notifications. Route exit codes through the private job alert channel and retain the report only in private monitoring storage.

## Check the consumer

1. Follow the [Railway review instructions](../../deploy/railway/catalog/README.md) to verify a private candidate in a temporary directory. Avoid substituting the checked-in baseline for a private candidate when diagnosing ingestion.
2. Check the production hold tag and any operational pause with the release owner. Get the UTC completion time of the last **verified forecast promotion** from release evidence. A successful code deployment, candidate creation time or model run time cannot establish this.
3. Run from the repository root using the catalog environment. Add `--hold` for an active hold. Omit `--last-promotion` when unknown and investigate the missing evidence. The JSON field will be null.

```sh
python -B -m forecast.public_monitor "$review_dir/data/forecasts/index.json" \
  --last-promotion "$verified_promotion_utc"
```

This checks the signed-out Pages index, each run manifest and harbor subset, and the three weather packs referenced by the deployed Tools manifest. It uses no browser session. For each of 11 datasets inspect the candidate, public and spatial run identifiers, age since run time, expiration and alerts. SHA-256 checks use the consumer's manifest digests. A checksum mismatch is distinct from a delivery failure or malformed metadata. A reported hold comes from the operator. A hold cannot suppress critical alerts. Never publish the report or include private URLs, logs or credentials in tickets.

## Check the rolling spatial edition

For #236, run a second probe with the same private candidate, promotion timestamp and hold state. Track the reports separately using `spatial_source` (`rolling` or `tools`). Until Tools switches sources, a successful rolling check alone cannot demonstrate that the user sees current grids.

```sh
python -B -m forecast.public_monitor "$review_dir/data/forecasts/index.json" \
  --rolling --last-promotion "$verified_promotion_utc"
```

The rolling probe reads `data/forecasts/spatial/latest.json`, verifies its manifest and three SHA-256-bound packs, and compares each model with its public latest pointer. It reads all 55 checksum-bound subsets, comparing grid coordinates, values (including nulls), stations, coverage, fields, units, times and conventions with the spatial packs. Require five verified views per dataset under `public.verified_views`. It verifies the exact public index digest before comparing models and checks the index and pointer again at the end. It never falls back to pinned grids. Check the following when investigating a critical report.

- `spatial_delivery` can mean the rolling pointer has never been published. Confirm the deployment marker before investigating producer health.
- `spatial_index_mismatch`, `public_index_changed` or `spatial_pointer_changed` can occur during release. Check whether the live publication marker changed and repeat the full signed-out check. Keep mixed cycles unavailable and investigate persistent divergence with the release owner.
- A critical `public_spatial_mismatch` indicates divergent source and grid content. Keep the affected grid unavailable even if both files individually pass their checksums. Compare the model and extent against the approved archive.
- `spatial_checksum` or `spatial_invalid` requires comparison with the approved immutable edition. Restore the index and pointer together under the protected recovery procedure if authorized.

## Route and recover

- **0, ok.** All three surfaces agree and remain fresh. Confirm recovery on the next poll and verify the [signed-out model view](https://town-of-provincetown.github.io/tools/harbormaster-forecast/models.html) before closing an incident.
- **1, warning.** A hold is active or fresh cycles differ. Notify the GIS / Catalog maintainer at the first mismatch. Escalate to the Harbormaster Office after two consecutive mismatches or 30 minutes without a completed probe. A public run ahead of the candidate calls for checking producer restoration before any further promotion.
- **2, critical.** Notify both owners immediately on expiry, invalid or missing inputs, failed downloads, checksum failures or conflicting expiry for one run. Preserve evidence. Verify the public bytes independently before attributing a fault to a provider. Keep stale and invalid values unavailable.

## Promotion failure or stale water

1. Compare the candidate with public runs. If the candidate is stale, check Railway refresh and provider status. If only public pointers lag, inspect holds, selected artifact, pin and release checks. If only fixed spatial packs lag, check the deployed Tools manifest and the [map release](maps-automation.md) independently. A Pages rebuild alone cannot update pinned weather grids.
2. Inspect water feeds in the separate 15-feed report. PVHM3 observations expire after 20 minutes and forecasts after six hours. Check measurement and issuance separately, keep gaps visible and rerun monitoring. A fresh model comparison cannot override a failed release gate. Follow the approved release policy before promoting any independent set of feeds.
3. On staging failure stop promotion. On live failure verify the [Catalog Pages workflow](../../.github/workflows/catalog-pages.yml) recovery results and compare restored pointers and checksums with the prior verified snapshot. Keep holds in place until the release owner confirms recovery. Use the [rollback procedure](forecast-monitoring.md) in an isolated copy for a bad cycle. Never overwrite immutable runs, force an older pointer, or extend expiry. If no valid rollback exists, keep the affected values unavailable and prepare a corrected forward release.
4. After owner-authorized recovery rerun this probe and the private checks. Record the selected immutable revision, verification UTC, outcome and remaining exclusions in the release record. Recheck through another provider cycle.

Rehearse frozen pointers, an expired public cycle with a fresh producer, delivery faults, corruption, hold handling and recovery offline with `python -B -m unittest discover -s tests/forecast -p test_public_monitor.py`.
