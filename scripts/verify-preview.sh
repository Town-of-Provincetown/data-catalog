#!/usr/bin/env bash
set -euo pipefail
export PYTHONDONTWRITEBYTECODE=1
export PROJ_USER_WRITABLE_DIRECTORY="$RUNNER_TEMP/catalog-proj"
mkdir -p "$PROJ_USER_WRITABLE_DIRECTORY"
grid="$PROJ_USER_WRITABLE_DIRECTORY/us_noaa_nehpgn.tif"
curl --retry 3 --max-time 30 -fsS https://cdn.proj.org/us_noaa_nehpgn.tif -o "$grid"
echo "e243921d524576f4fd2826eb25da4cda278acb62702ff5e8115620661961af6d  $grid" | sha256sum -c -
for suite in tests/consumer tests/reference tests/browser tests/observations/policy tests/forecast products/water; do
  python -B -m unittest discover -s "$suite"
done
node --test tests/forecast/*.mjs
python -B -m browser.build
python -B -m scripts.forecast_candidate apply
printf '%s\n' "$GITHUB_SHA" > browser/revision.txt
python -B - <<'PY'
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread
from urllib.request import urlopen
with ThreadingHTTPServer(('127.0.0.1',0),partial(SimpleHTTPRequestHandler,directory='browser')) as server:
    Thread(target=server.serve_forever,daemon=True).start()
    for name in ['index.html','revision.txt','forecast/index.html','data/catalog.json','data/forecasts/index.json']:
        with urlopen(f'http://127.0.0.1:{server.server_port}/{name}',timeout=10) as response:
            if response.read()!=(Path('browser')/name).read_bytes():
                raise ValueError(name)
    server.shutdown()
PY
