"""Check whether a monitored cycle can advance the public model index.

Only a hint for scheduling. The protected publisher independently verifies
the entire archive, current public release, holds and review digest.
"""
from datetime import datetime, timedelta, timezone
import json
import os

from deploy.railway.catalog.worker import Candidates, MONITOR
from forecast.monitor import DEFAULT_POLICY_PATH, summarize_feeds
from forecast.snapshot import read
from forecast.timegrid import parse_utc
from forecast.validator import validate_catalog_index, validate_health_report
from scripts.pages_snapshot import fetch


def advances(report, public, now):
    validate_health_report(report)
    validate_catalog_index(public)
    policy = {p['feed_id'] for p in read(DEFAULT_POLICY_PATH)['feeds']}
    models = {k for k in policy if k.startswith('forecast.')}
    feeds = report['feeds']
    if (set(feeds) != policy or set(public['datasets']) != models
            or report.get('simulated_outage') is not False
            or report['summary'] != summarize_feeds(feeds)):
        raise ValueError('Incomplete or simulated inputs')
    generated = parse_utc(report['generated_at'])
    if not now - timedelta(minutes=30) <= generated <= now:
        raise ValueError('Monitor overdue or ahead of clock')
    changed = []
    for key in sorted(models):
        feed = feeds[key]
        if (feed['status'] != 'fresh' or feed['feed_id'] != key
                or feed['dataset'] != key or feed['retained_last_good']
                or parse_utc(feed['expires_at']) <= now):
            raise ValueError(f'Model unavailable: {key}')
        cycle = parse_utc(feed['run_time'])
        if key.startswith('forecast.wind.'):
            pressure = feeds[key.replace('.wind.', '.pressure.')]
            if feed['run_time'] != pressure['run_time']:
                raise ValueError('Unpaired wind and pressure')
        published = parse_utc(public['datasets'][key]['run_time'])
        if cycle < published or cycle > now:
            raise ValueError(f'Invalid cycle ordering: {key}')
        if cycle > published:
            changed.append(key)
    return changed


def main():
    report = json.loads(Candidates().read(MONITOR))
    index = json.loads(fetch('data/forecasts/index.json'))
    changes = advances(report, index, datetime.now(timezone.utc))
    print(f'{len(changes)} of {len(index["datasets"])} models ahead of public release')
    if os.environ.get('GITHUB_OUTPUT'):
        with open(os.environ['GITHUB_OUTPUT'], 'a') as out:
            print('due=' + ('true' if changes else 'false'), file=out)


if __name__ == '__main__':
    main()
