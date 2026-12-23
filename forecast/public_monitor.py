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

from .regions import REGION_ORDER
from .spatial.builder import LAYER_CONFIG
from .timegrid import format_utc, parse_utc

PAGES = 'https://town-of-provincetown.github.io/'
ROOT = PAGES + 'data-catalog/data/forecasts/'
SPATIAL = ROOT + 'spatial/'
MAPS = PAGES + 'tools/harbormaster-forecast/maps/manifest.json'
DELIVERY = 'https://maps-delivery-production.up.railway.app/v1/maps/editions/'
HOLD_REF = 'refs/tags/production-hold'
HOLD_URL = 'https://api.github.com/repos/Town-of-Provincetown/data-catalog/git/matching-refs/tags/production-hold'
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


def download(get, url, digest=None):
    try:
        raw = get(url)
    except (OSError, HTTPException, ValueError):
        raise Failure('delivery') from None
    if len(raw) > MAX_BYTES:
        raise Failure('oversize')
    if digest is not None and hashlib.sha256(raw).hexdigest() != digest:
        raise Failure('checksum')
    return raw


def read(get, url, digest=None):
    return json.loads(download(get, url, digest))


def index_snapshot(get):
    raw = download(get, ROOT + 'index.json')
    return {'doc': json.loads(raw), 'digest': hashlib.sha256(raw).hexdigest()}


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


def subsets(get, dataset, entry, pack):
    layer, model = dataset.split('.')[1:]
    base = ROOT + 'runs/' + dataset + '/' + entry['current_run'] + '/'
    manifest = read(get, base + 'manifest.json')
    forecast(manifest)
    check(manifest['run_id'] == entry['current_run'] and manifest['layer'] == layer)
    fields = ('dataset', 'model_id', 'run_time', 'issued_at', 'expires_at')
    check(all(manifest[k] == entry[k] for k in fields))
    if 'units' in pack:
        latest = read(get, ROOT + 'latest/' + dataset + '.json')
        check(latest['dataset'] == dataset and latest['current_run'] == entry['current_run']
              and latest['manifest_path'] == entry['manifest_path'] == base[len(ROOT):] + 'manifest.json')
        check(set(manifest['subsets']) == set(REGION_ORDER))
        item = pack['models'][model]
        if manifest['units'] != pack['units'] or manifest['valid_times'] != item['valid_times']:
            raise Failure('spatial_mismatch')
    for region in REGION_ORDER if 'units' in pack else ('harbor',):
        file = manifest['subsets'][region]
        check(file['path'] == layer + '/' + region + '.json' and isinstance(file['sha256'], str))
        subset = read(get, base + file['path'], file['sha256'])
        forecast(subset)
        check(subset['region'] == region and subset['layer'] == layer
              and subset['run_id'] == entry['current_run'] and all(subset[k] == entry[k] for k in fields))
        if 'units' in pack:
            view = item['views'][region]
            if (subset['units'] != pack['units'] or subset['coverage']['status'] != file['status']
                    or any(subset[k] != item[k] for k in ('valid_times', 'conventions'))
                    or any(subset[k] != view[k] for k in ('region', 'fields', 'stations', 'grid', 'data', 'coverage'))):
                raise Failure('spatial_mismatch')
    return {'verified_views': len(REGION_ORDER)} if 'units' in pack else {}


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


def rolling_manifest(get, public):
    pointer = read(get, SPATIAL + 'latest.json')
    digest = pointer['sha256']
    check(pointer['schema_version'] == 1 and re.fullmatch('[a-f0-9]{64}', digest))
    base = SPATIAL + 'editions/' + digest + '/'
    manifest = read(get, base + 'manifest.json', digest)
    check(manifest['schema_version'] == 1)
    assets = manifest['assets']
    check(len(assets) == len(LAYER_CONFIG) and
          {a['id'] for a in assets} == {cfg['asset_id'] for cfg in LAYER_CONFIG.values()})
    expected = {cfg['dataset_prefix'] + '.' + m for cfg in LAYER_CONFIG.values() for m in cfg['models']}
    check(set(manifest['runs']) == expected)
    for model in LAYER_CONFIG['wind']['models']:
        check(manifest['runs']['forecast.wind.' + model] == manifest['runs']['forecast.pressure.' + model])
    if 'digest' in public and manifest['index_sha256'] != public['digest']:
        raise Failure('index_mismatch')
    return {'doc': manifest, 'base': base, 'pointer': pointer}


def rolling_pack(get, manifest, layer, cfg, public):
    if 'error' in manifest:
        raise Failure(manifest['error'])
    doc = manifest['doc']
    asset, = [a for a in doc['assets'] if a['id'] == cfg['asset_id']]
    check(asset['path'] == cfg['filename'] and isinstance(asset['sha256'], str))
    pack = read(get, manifest['base'] + cfg['filename'], asset['sha256'])
    forecast(pack)
    check(pack['schema_version'] == 1 and pack['asset_id'] == cfg['asset_id']
          and pack['layer'] == layer and pack['edition'] == doc['edition']
          and set(pack['models']) == set(cfg['models']))
    for model, item in pack['models'].items():
        key = cfg['dataset_prefix'] + '.' + model
        check(item['run_id'] == doc['runs'][key] and set(item['views']) == set(REGION_ORDER))
        if 'doc' in public:
            entry = public['doc']['datasets'][key]
            check(item['run_id'] == entry['current_run']
                  and all(item[k] == entry[k] for k in ('run_time', 'issued_at', 'expires_at')))
    return {'models': pack['models'], 'units': pack['units']}


def compare(dataset, candidate, public, pack, now, get):
    producer = attempt(lambda: indexed(candidate, dataset, now))
    point = attempt(lambda: indexed(public, dataset, now))
    if 'error' not in point:
        point.update(attempt(lambda: subsets(get, dataset, public['doc']['datasets'][dataset], pack)))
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


def hold_snapshot(get):
    # matching-refs returns [] for an absent tag. HTTP errors are never evidence of clearance.
    refs = read(get, HOLD_URL)
    check(isinstance(refs, list))
    revision = None
    for item in refs:
        ref = item['ref']
        check(isinstance(ref, str) and ref.startswith(HOLD_REF))
        if ref == HOLD_REF:
            check(revision is None and item['object']['type'] == 'commit')
            revision = item['object']['sha']
            check(re.fullmatch('[0-9a-f]{40}', revision))
    return {'revision': revision}


def run(candidate_index, *, last_promotion=None, hold=False, check_hold=False,
        rolling=False, now=None, get=fetch):
    """Return a private report. Promotion time comes only from verified release evidence."""
    now = now or datetime.now(timezone.utc)
    promotion = parse_utc(last_promotion) if last_promotion else None
    if promotion and promotion > now:
        raise ValueError('Future promotion')
    first_hold = attempt(lambda: hold_snapshot(get)) if check_hold else None
    public = attempt(lambda: index_snapshot(get))
    manifest = (attempt(lambda: rolling_manifest(get, public)) if rolling else
                attempt(lambda: {'doc': read(get, MAPS)}))
    candidate = {'doc': candidate_index}
    rows = {}
    with ThreadPoolExecutor(max_workers=4) as pool:
        for layer, cfg in LAYER_CONFIG.items():
            pack = (attempt(lambda: rolling_pack(get, manifest, layer, cfg, public)) if rolling else
                    attempt(lambda: spatial(get, manifest, cfg)))
            for model in cfg['models']:
                key = cfg['dataset_prefix'] + '.' + model
                rows[key] = pool.submit(compare, key, candidate, public, pack, now, get)
    datasets = {key: task.result() for key, task in rows.items()}
    if rolling and 'pointer' in manifest:
        final = attempt(lambda: {'pointer': read(get, SPATIAL + 'latest.json')})
        if final.get('pointer') != manifest['pointer']:
            for row in datasets.values():
                row['alerts'].append('spatial_' + final.get('error', 'pointer_changed'))
                row['status'] = 'critical'
        final_index = attempt(lambda: index_snapshot(get))
        if final_index.get('digest') != public.get('digest'):
            for row in datasets.values():
                row['alerts'].append('public_' + final_index.get('error', 'index_changed'))
                row['status'] = 'critical'
    statuses = {row['status'] for row in datasets.values()}
    publication_alerts = []
    revision = None
    if check_hold:
        final_hold = attempt(lambda: hold_snapshot(get))
        error = first_hold.get('error') or final_hold.get('error')
        if error or first_hold != final_hold:
            publication_alerts.append('hold_' + (error or 'changed'))
            hold = True if hold else None
            statuses.add('critical')
        else:
            revision = first_hold['revision']
            hold = hold or revision is not None
        if not last_promotion:
            publication_alerts.append('promotion_unknown')
            statuses.add('warning')
    if hold:
        publication_alerts.append('production_hold')
    return dict(checked_at=format_utc(now), hold=hold, hold_revision=revision,
                publication_alerts=publication_alerts,
                spatial_source='rolling' if rolling else 'tools',
                last_promotion=format_utc(promotion) if promotion else None,
                status='critical' if 'critical' in statuses else
                       'warning' if 'warning' in statuses or hold else 'ok',
                datasets=datasets)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('candidate', type=Path)
    parser.add_argument('--last-promotion')
    parser.add_argument('--hold', action='store_true')
    parser.add_argument('--check-hold', action='store_true',
                        help='Check the public production-hold tag before and after delivery')
    parser.add_argument('--rolling', action='store_true', help='Check the rolling Pages spatial edition')
    args = parser.parse_args()
    try:
        result = run(json.loads(args.candidate.read_bytes()),
                     last_promotion=args.last_promotion, hold=args.hold, check_hold=args.check_hold,
                     rolling=args.rolling)
    except (OSError, ValueError, RecursionError):
        result = {'status': 'critical', 'error': 'invalid_input'}
    print(json.dumps(result, sort_keys=True))
    return {'ok': 0, 'warning': 1, 'critical': 2}[result['status']]


if __name__ == '__main__':
    raise SystemExit(main())
