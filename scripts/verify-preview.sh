#!/usr/bin/env bash
set -euo pipefail

# Fixture deployments exercise their own release modes. Keep the caller's
# model-only selection in the later Pages steps, outside this preview process.
unset ROLLING_FORECAST SPATIAL_FORECAST
export PYTHONDONTWRITEBYTECODE=1
TMP_BASE="${RUNNER_TEMP:-${TMPDIR:-/tmp}}"
REV="${GITHUB_SHA:-$(git rev-parse HEAD)}"
export PROJ_USER_WRITABLE_DIRECTORY="$TMP_BASE/catalog-proj"
mkdir -p "$PROJ_USER_WRITABLE_DIRECTORY"

grid="$PROJ_USER_WRITABLE_DIRECTORY/us_noaa_nehpgn.tif"
expected_sha="e243921d524576f4fd2826eb25da4cda278acb62702ff5e8115620661961af6d"
if [[ ! -f "$grid" ]] || ! echo "$expected_sha  $grid" | sha256sum -c - >/dev/null 2>&1; then
  curl --retry 3 --retry-delay 2 --max-time 30 -fsS https://cdn.proj.org/us_noaa_nehpgn.tif -o "$grid"
fi
echo "$expected_sha  $grid" | sha256sum -c -

for suite in tests/consumer tests/reference tests/browser tests/observations/policy tests/forecast products/water; do
  python -B -m unittest discover -s "$suite"
done
python -B -m unittest discover -s tests/maps -p 'test_*spatial*.py'
node --test tests/browser/*.mjs tests/forecast/*.mjs tests/maps/test_spatial_weather_client.mjs

python -B -m browser.build \
  --supplement releases/supplements/v6-weather-harbor-archive/2026-12-24.1.json \
  --supplement releases/supplements/v7-weather-harbor-live/2026-12-24.1.json \
  --supplement releases/supplements/v8-drawings-ferry-barge/2026-12-29.1.json \
  --supplement releases/supplements/v9-drawings-macmillan/2026-12-29.1.json \
  --supplement releases/supplements/v10-bathymetry-survey/2026-12-29.1.json
python -B -m scripts.forecast_candidate apply
printf '%s\n' "$REV" > browser/revision.txt

python -B - <<'PY'
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread
from urllib.request import urlopen

with ThreadingHTTPServer(('127.0.0.1', 0), partial(SimpleHTTPRequestHandler, directory='browser')) as server:
    Thread(target=server.serve_forever, daemon=True).start()
    for name in [
        'index.html',
        'revision.txt',
        'forecast/index.html',
        'data/catalog.json',
        'data/observations.json',
        'data/forecasts/index.json',
    ]:
        with urlopen(f'http://127.0.0.1:{server.server_port}/{name}', timeout=10) as response:
            if response.read() != (Path('browser') / name).read_bytes():
                raise ValueError(name)
    server.shutdown()
PY
