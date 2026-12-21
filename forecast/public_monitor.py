"""Read-only, signed-out checks of the forecast surfaces used by Harbormaster."""

import argparse
import hashlib
import json
import re
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from http.client import HTTPException
from pathlib import Path

from .spatial.builder import LAYER_CONFIG
from .timegrid import format_utc, parse_utc

PAGES = 'https://town-of-provincetown.github.io/'
ROOT = PAGES + 'data-catalog/data/forecasts/'
MAPS = PAGES + 'tools/harbormaster-forecast/maps/manifest.json'
DELIVERY = 'https://maps-delivery-production.up.railway.app/v1/maps/editions/'
MAX_BYTES = 8 * 1024 * 1024


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def fetch(url):
    req = urllib.request.Request(url, headers={'Cache-Control': 'no-cache'})
    with urllib.request.build_opener(NoRedirect).open(req, timeout=10) as response:
        return response.read(MAX_BYTES + 1)


class Failure(Exception):
    """Only fixed reason codes may leave the probe."""


def read(get, url, digest=None):
    try:
        raw = get(url)
    except (OSError, HTTPException, ValueError):
        raise Failure('delivery') from None
    if len(raw) > MAX_BYTES:
        raise Failure('oversize')
    if digest is not None and hashlib.sha256(raw).hexdigest() != digest:
        raise Failure('checksum')
    return json.loads(raw)


def check(condition):
    if not condition:
        raise Failure('invalid')


def forecast(doc):
    check(doc['data_kind'] == 'forecast' and doc['synthetic'] is False)


def cycle(entry, dataset, now, key):
    check(entry['dataset'] == dataset and entry['model_id'] == dataset.split('.')[2])
    start = parse_utc(entry['run_time'])
    end = parse_utc(entry['expires_at'])
    run = start.strftime('%Y%m%dT%H%MZ')
    check(entry[key] == run and start <= now and start < end)
    return dict(run=run, age_seconds=int((now - start).total_seconds()),
                expires_at=format_utc(end), expired=now >= end)


def attempt(callback):
    try:
        return callback()
    except Failure as exc:
        return {'error': str(exc)}
    except (KeyError, TypeError, ValueError, OverflowError, RecursionError, IndexError):
        return {'error': 'invalid'}


def indexed(index, dataset, now):
    if 'error' in index:
        raise Failure(index['error'])
    entry = index['doc']['datasets'][dataset]
    forecast(entry)
    return cycle(entry, dataset, now, 'current_run')


def harbor(get, dataset, entry):
    layer = dataset.split('.')[1]
    base = ROOT + 'runs/' + dataset + '/' + entry['current_run'] + '/'
    manifest = read(get, base + 'manifest.json')
    file = manifest['subsets']['harbor']
    check(file['path'] == layer + '/harbor.json' and isinstance(file['sha256'], str))
    subset = read(get, base + file['path'], file['sha256'])
    check(subset['region'] == 'harbor')
    for doc in (manifest, subset):
        forecast(doc)
        check(doc['run_id'] == entry['current_run'] and doc['layer'] == layer)
        for field in ('dataset', 'model_id', 'run_time', 'issued_at', 'expires_at'):
            check(doc[field] == entry[field])
    return {}


def spatial(get, manifest, cfg):
    if 'error' in manifest:
        raise Failure(manifest['error'])
    asset, = [a for a in manifest['doc']['assets'] if a['id'] == cfg['asset_id']]
    check(re.fullmatch(r'[0-9.-]+', asset['edition']) and asset['edition'] not in ('.', '..'))
    url = DELIVERY + cfg['asset_id'] + '/' + asset['edition'] + '/' + cfg['filename']
    check(asset['url'] == url and isinstance(asset['sha256'], str))
    pack = read(get, url, asset['sha256'])
    forecast(pack)
    check(pack['asset_id'] == cfg['asset_id'] and pack['edition'] == asset['edition'])
    return {'models': pack['models']}


def compare(dataset, candidate, public, pack, now, get):
    producer = attempt(lambda: indexed(candidate, dataset, now))
    point = attempt(lambda: indexed(public, dataset, now))
    if 'error' not in point:
        point.update(attempt(lambda: harbor(get, dataset, public['doc']['datasets'][dataset])))
    model = dataset.split('.')[2]
    grid = pack if 'error' in pack else attempt(
        lambda: cycle(pack['models'][model], dataset, now, 'run_id'))
    alerts = []
    for name, value in [('candidate', producer), ('public', point), ('spatial', grid)]:
        if 'error' in value:
            alerts.append(name + '_' + value['error'])
        if value.get('expired'):
            alerts.append(name + '_expired')
    critical = bool(alerts)
    if 'run' in producer:
        for name, value in [('public', point), ('spatial', grid)]:
            if 'run' in value and value['run'] != producer['run']:
                alerts.append(name + ('_behind' if value['run'] < producer['run'] else '_ahead'))
            elif value.get('run') and value['expires_at'] != producer['expires_at']:
                alerts.append(name + '_expiry_mismatch')
                critical = True
    if 'run' in point and 'run' in grid and point['run'] != grid['run']:
        alerts.append('public_spatial_mismatch')
    return dict(candidate=producer, public=point, spatial=grid, alerts=alerts,
                status='critical' if critical else 'warning' if alerts else 'ok')


def run(candidate_index, *, last_promotion=None, hold=False, now=None, get=fetch):
    """Return a private report. Promotion time comes only from verified release evidence."""
    now = now or datetime.now(timezone.utc)
    public = attempt(lambda: {'doc': read(get, ROOT + 'index.json')})
    manifest = attempt(lambda: {'doc': read(get, MAPS)})
    candidate = {'doc': candidate_index}
    rows = {}
    with ThreadPoolExecutor(max_workers=4) as pool:
        for cfg in LAYER_CONFIG.values():
            pack = attempt(lambda: spatial(get, manifest, cfg))
            for model in cfg['models']:
                key = cfg['dataset_prefix'] + '.' + model
                rows[key] = pool.submit(compare, key, candidate, public, pack, now, get)
    datasets = {key: task.result() for key, task in rows.items()}
    statuses = {row['status'] for row in datasets.values()}
    return dict(checked_at=format_utc(now), hold=bool(hold),
                last_promotion=format_utc(parse_utc(last_promotion)) if last_promotion else None,
                status='critical' if 'critical' in statuses else
                       'warning' if 'warning' in statuses or hold else 'ok',
                datasets=datasets)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('candidate', type=Path)
    parser.add_argument('--last-promotion')
    parser.add_argument('--hold', action='store_true')
    args = parser.parse_args()
    try:
        result = run(json.loads(args.candidate.read_bytes()),
                     last_promotion=args.last_promotion, hold=args.hold)
    except (OSError, ValueError, RecursionError):
        result = {'status': 'critical', 'error': 'invalid_input'}
    print(json.dumps(result, sort_keys=True))
    return {'ok': 0, 'warning': 1, 'critical': 2}[result['status']]


if __name__ == '__main__':
    raise SystemExit(main())
