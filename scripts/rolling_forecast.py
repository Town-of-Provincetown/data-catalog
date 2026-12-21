"""Prepare a model-only Pages release from the private Railway candidate."""
import argparse
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import shutil
import tempfile

from deploy.railway.catalog.worker import Candidates, MONITOR, SNAPSHOT, restore as unpack
from forecast.monitor import DEFAULT_POLICY_PATH, summarize_feeds
from forecast.snapshot import read, restore
from forecast.timegrid import parse_utc
from forecast.validator import validate_health_report
from scripts.release_catalog import check


def validate(root, prior, now=None):
    """Recheck the staged bytes, including after waiting for release approval."""
    now = now or datetime.now(timezone.utc)
    check(root, prior, now=now)
    forecasts = root / 'data/forecasts'
    models = read(forecasts / 'index.json')['datasets']
    previous = read(prior / 'data/forecasts/index.json')['datasets']
    policy = {f['feed_id']: f for f in read(DEFAULT_POLICY_PATH)['feeds']}
    required = {k for k in policy if k.startswith('forecast.')}
    health = read(root / 'data' / MONITOR)
    validate_health_report(health)
    feeds = health['feeds']
    if (set(models) != required or set(previous) != required or set(feeds) != set(policy)
            or health.get('simulated_outage') is not False or health['summary'] != summarize_feeds(feeds)):
        raise ValueError('Incomplete or simulated release')
    generated = parse_utc(health['generated_at'])
    if not now - timedelta(minutes=30) <= generated <= now:
        raise ValueError('Monitor report outside the 30 minute review window')
    for key, feed in feeds.items():
        if feed['feed_id'] != key or feed['dataset'] != key or feed['data_kind'] != policy[key]['data_kind']:
            raise ValueError(f'Unexpected health identity for {key}')
    changed = []
    for key, entry in models.items():
        feed = feeds[key]
        run = entry['current_run']
        manifest = read(forecasts / entry['manifest_path'])
        _, layer, model = key.split('.')
        if (entry['dataset'] != key or manifest['layer'] != layer or manifest['model_id'] != model
                or feed['status'] != 'fresh' or feed['synthetic']
                or feed['retained_last_good'] or parse_utc(feed['last_attempt']) > generated
                or now - parse_utc(entry['run_time']) > timedelta(seconds=policy[key]['max_age_seconds'])
                or any(feed['checks'].get(k) is not True for k in ('bundle_valid', 'checksums_ok', 'freshness_ok'))
                or any(feed[k] != entry[k] for k in ('run_time', 'expires_at'))
                or any(manifest[k] != entry[k] for k in ('run_time', 'issued_at', 'expires_at'))
                or parse_utc(entry['run_time']).strftime('%Y%m%dT%H%MZ') != run
                or parse_utc(entry['issued_at']) > now
                or parse_utc(entry['run_time']) > now):
            raise ValueError(f'Unverified model cycle for {key}')
        harbor = manifest['subsets']['harbor']
        if harbor['path'] != f'{layer}/harbor.json' or not harbor.get('sha256'):
            raise ValueError(f'Invalid harbor path or checksum for {key}')
        subset = read((forecasts / entry['manifest_path']).parent / harbor['path'])
        if subset['region'] != 'harbor' or any(subset[k] != entry[k] for k in ('issued_at', 'expires_at')):
            raise ValueError(f'Harbor subset mismatch for {key}')
        if key.startswith('forecast.wind.') and models[key.replace('.wind.', '.pressure.')]['current_run'] != run:
            raise ValueError(f'Misaligned pressure cycle for {key}')
        if run != previous[key]['current_run']:
            changed.append(key)
    return sorted(changed)


def prepare(store, prior, output, now=None):
    """Copy only verified forecast paths into a clone of the last public root."""
    if Path('forecast/release-candidate.json').exists():
        raise ValueError('A pinned release takes precedence')
    with tempfile.TemporaryDirectory() as tmp:
        incoming = Path(tmp)
        unpack(store, incoming / 'forecasts')
        if not store.etags[SNAPSHOT]:
            raise ValueError('Missing Railway snapshot')
        report = json.loads(store.read(MONITOR))
        validate_health_report(report)
        # Never publish provider exceptions or private worker diagnostics.
        for feed in report['feeds'].values():
            if feed.get('failure_reason'):
                feed['failure_reason'] = feed['status']
        (incoming / MONITOR).write_text(json.dumps(report, indent=2) + '\n')
        shutil.copytree(prior, output)
        restore(incoming, output / 'data')
        if read(output / 'data' / MONITOR) != report:
            raise ValueError('Refusing an older monitor report')
        return validate(output, prior, now)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=['prepare', 'verify'])
    parser.add_argument('root', type=Path)
    parser.add_argument('prior', type=Path)
    args = parser.parse_args()
    if args.action == 'verify':
        if not validate(args.root, args.prior):
            raise ValueError('No advancing model cycles')
        return
    for name in ('AWS_ACCESS_KEY_ID', 'AWS_SECRET_ACCESS_KEY', 'AWS_DEFAULT_REGION',
                 'AWS_ENDPOINT_URL_S3', 'CATALOG_BUCKET'):
        if not os.environ.get(name):
            raise SystemExit(f'Missing candidate reader setting: {name}')
    if not os.environ['AWS_ENDPOINT_URL_S3'].startswith('https://'):
        raise SystemExit('An HTTPS storage endpoint is required')
    changed = prepare(Candidates(), args.prior, args.root)
    print('Advancing datasets:', ', '.join(changed) or 'none')
    if os.getenv('GITHUB_OUTPUT'):
        with open(os.environ['GITHUB_OUTPUT'], 'a') as output:
            print('changed=' + ('true' if changed else 'false'), file=output)


if __name__ == '__main__':
    main()
