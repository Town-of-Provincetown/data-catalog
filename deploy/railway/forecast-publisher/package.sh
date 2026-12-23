#!/usr/bin/env bash
# Package an exact reviewed commit from the repository root. No working files.
set -euo pipefail
revision="${1:?commit required}"
dest="${2:?new output directory required}"
mkdir "$dest"
git archive "$revision" \
  forecast/{__init__,regions,timegrid,units,validator,monitor,snapshot,model_layers,public_monitor}.py \
  forecast/schema forecast/monitoring_policy.json \
  scripts/health/{__init__,check_sources}.py scripts/{forecast_due,pages_snapshot}.py \
  deploy/railway/catalog/{worker,dispatch,watch}.py \
  deploy/railway/forecast-publisher/{Dockerfile,railway.json} | tar -x -C "$dest"
mv "$dest/deploy/railway/forecast-publisher/Dockerfile" "$dest/Dockerfile"
mv "$dest/deploy/railway/forecast-publisher/railway.json" "$dest/railway.json"
