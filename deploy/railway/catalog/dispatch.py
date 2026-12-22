"""Request one protected model publication from a scheduled Railway job."""
from datetime import datetime, timezone
import json
import os
import sys
from urllib.error import HTTPError
from urllib.request import Request, HTTPRedirectHandler, build_opener

from deploy.railway.catalog.worker import Candidates, MONITOR
from scripts.forecast_due import advances
from scripts.pages_snapshot import fetch

API = 'https://api.github.com/repos/Town-of-Provincetown/data-catalog'
WORKFLOW = '/actions/workflows/catalog-pages.yml'
HOLD = 'refs/tags/production-hold'


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def github(path, payload=None):
    headers = {'Accept': 'application/vnd.github+json',
               'X-GitHub-Api-Version': '2026-03-10',
               'User-Agent': 'Provincetown-Forecast-Publisher'}
    if path.startswith('/actions/'):
        key = os.environ['FORECAST_DISPATCH_TOKEN'].strip()
        if not key.startswith('github_pat_'):
            raise ValueError('Expected repository-specific credential')
        headers['Authorization'] = 'Bearer ' + key
    data = None
    if payload is not None:
        headers['Content-Type'] = 'application/json'
        data = json.dumps(payload).encode()
    request = Request(API + path, data=data, headers=headers)
    with build_opener(NoRedirect).open(request, timeout=20) as response:
        return json.load(response)


def tick(store, *, api=github, dry_run=False):
    report = json.loads(store.read(MONITOR))
    public = json.loads(fetch('data/forecasts/index.json'))
    changed = advances(report, public, datetime.now(timezone.utc))
    if not changed and not dry_run:
        return {'status': 'unchanged'}
    refs = api('/git/matching-refs/tags/production-hold')
    if any(ref['ref'] == HOLD for ref in refs):
        return {'status': 'hold'}
    recent = api(WORKFLOW + '/runs?branch=production&per_page=30')['workflow_runs']
    if any(run['status'] != 'completed' for run in recent):
        return {'status': 'busy'}
    if dry_run:
        return {'status': 'dry-run', 'advances': len(changed)}
    # Do not retry a POST after an ambiguous response. The next independent
    # tick checks the public index and active runs before requesting again.
    receipt = api(WORKFLOW + '/dispatches', {'ref': 'production', 'inputs': {'rolling': True}})
    return {'status': 'requested', 'advances': len(changed),
            'workflow_run_id': int(receipt['workflow_run_id'])}


def main():
    if sys.argv[1:] not in ([], ['--dry-run']):
        raise SystemExit('Expected no arguments or --dry-run')
    try:
        result = tick(Candidates(), dry_run=bool(sys.argv[1:]))
    except Exception as exc:
        # Never log provider responses, bucket names, credentials or URLs.
        result = {'status': 'error', 'reason': type(exc).__name__}
        if isinstance(exc, HTTPError):
            result['http_status'] = exc.code
    print(json.dumps({**result, 'at': datetime.now(timezone.utc).isoformat()}))
    return int(result['status'] == 'error')


if __name__ == '__main__':
    sys.exit(main())
