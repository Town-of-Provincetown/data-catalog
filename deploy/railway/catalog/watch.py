"""Publish first. Independently compare private monitor cycles with signed-out delivery."""
from datetime import datetime, timedelta, timezone
import json
import sys
import time

from forecast.public_monitor import run
from forecast.timegrid import parse_utc
from forecast.validator import validate_health_report
from . import dispatch
from .worker import Candidates, MONITOR

ALERT = '/actions/workflows/forecast-alert.yml/dispatches'
WINDOW = 15 * 60


def promotion(api):
    # Pushes carry forward old cycles. A successful no-op also has no publish job.
    runs = api(dispatch.WORKFLOW + '/runs?branch=production&event=workflow_dispatch&status=success&per_page=30')
    for item in runs['workflow_runs']:
        if (item['head_branch'] != 'production' or item['event'] != 'workflow_dispatch'
                or item['conclusion'] != 'success'):
            continue
        path = f"/actions/runs/{int(item['id'])}/attempts/{int(item['run_attempt'])}/jobs"
        for job in api(path)['jobs']:
            if job['name'] == 'publish' and job['conclusion'] == 'success':
                if any(s['name'] == 'Verify live production publication' and s['conclusion'] == 'success'
                       for s in job['steps']):
                    return job['completed_at']
    return None


def producer(report, now):
    # The read-only publisher verifies the object's digest in Candidates.read.
    validate_health_report(report)
    stamp = parse_utc(report['generated_at'])
    if report['simulated_outage'] or not now - timedelta(minutes=30) <= stamp <= now:
        raise ValueError('Invalid monitor')
    entries = {}
    for name, feed in report['feeds'].items():
        if not name.startswith('forecast.'):
            continue
        if (feed['status'] != 'fresh' or feed['retained_last_good'] or feed['synthetic']
                or feed['dataset'] != name or feed['feed_id'] != name
                or feed['data_kind'] != 'forecast' or not feed['checks']['checksums_ok']
                or not feed['checks']['bundle_valid']):
            continue
        entries[name] = dict(feed, model_id=name.split('.')[2],
                             current_run=parse_utc(feed['run_time']).strftime('%Y%m%dT%H%MZ'))
    return {'datasets': entries}


def inspect(store, api, now):
    alerts = []
    try:
        candidate = producer(json.loads(store.read(MONITOR)), now)
    except Exception:
        candidate = {'datasets': {}}
        alerts.append('producer_unavailable')
    try:
        verified = promotion(api)
    except Exception:
        verified = None
    result = run(candidate, last_promotion=verified, check_hold=True, rolling=True, now=now)
    alerts.extend(result['publication_alerts'])
    rows = result['datasets'].values()
    for row in rows:
        alerts.extend(row['alerts'])
    remaining = [int((parse_utc(r['public']['expires_at']) - now).total_seconds())
                 for r in rows if 'expires_at' in r['public']]
    if remaining and 0 < min(remaining) <= WINDOW:
        alerts.append('near_expiry')
        if result['status'] == 'ok':
            result['status'] = 'warning'
    result.update(alerts=sorted(set(alerts)), seconds_left=min(remaining, default=None),
                  views=sum(row['public'].get('verified_views', 0) for row in rows))
    return result


def state(result):
    if result['status'] == 'critical':
        return 'critical'
    if result['hold']:
        return 'held'
    if 'near_expiry' in result['alerts']:
        return 'expiring'
    return 'warning' if result['status'] == 'warning' else 'healthy'


def notify(api, value):
    # All content and the sole destination are fixed in the protected workflow.
    response = api(ALERT, {'ref': 'production', 'inputs': {'state': value}})
    return int(response['workflow_run_id'])


def main():
    if sys.argv[1:] not in ([], ['--probe']):
        raise SystemExit('Expected no arguments or --probe')
    probe = bool(sys.argv[1:])
    failed = False
    if not probe:
        # At :48 allow the :45 monitor to finish. Never repeat a failed POST.
        now = datetime.now(timezone.utc)
        if now.minute in (48, 49):
            for _ in range(4):
                try:
                    last = parse_utc(json.loads(Candidates().read(MONITOR))['generated_at'])
                except Exception:
                    break
                if last >= now.replace(minute=45, second=0, microsecond=0):
                    break
                time.sleep(15)
        failed = bool(dispatch.main())
    try:
        result = inspect(Candidates(), dispatch.github, datetime.now(timezone.utc))
        value = state(result)
        if failed and value == 'healthy':
            value = 'warning'
        print(json.dumps({'probe': value, **result}), flush=True)
    except Exception as exc:
        value = 'critical'
        print(json.dumps({'probe': value, 'error': type(exc).__name__}), flush=True)
    if not probe:
        try:
            print(json.dumps({'notification_run': notify(dispatch.github, value)}))
        except Exception as exc:
            print(json.dumps({'notification_error': type(exc).__name__}))
            return 1
    return int(failed or value == 'critical')


if __name__ == '__main__':
    sys.exit(main())
