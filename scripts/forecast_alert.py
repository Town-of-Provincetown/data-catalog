"""Relay fixed Forecast states only. Never put a producer report in GitHub."""
from datetime import datetime, timedelta, timezone
import json
import os
import subprocess

REPO = 'repos/Town-of-Provincetown/data-catalog'
THREAD = REPO + '/issues/252/comments'
WORKFLOW = REPO + '/actions/workflows/forecast-alert.yml/runs'
MESSAGES = {
    'critical': 'Critical · Forecast data or verification is unavailable, expired or inconsistent. Check delivery and producer health now.',
    'held': 'Warning · Catalog publication is on hold. Verify the failed release and recovery record.',
    'warning': 'Warning · Forecast cycles or publication evidence need review. Check the next delivery.',
    'expiring': 'Warning · Public guidance expires within 15 minutes. Check the pending release.',
    'missing': 'Critical · No confirmed Forecast probe for 30 minutes. Check timer and notification delivery.',
    'healthy': 'Recovered · The latest producer, publication and signed-out spatial checks passed.',
    'drill': 'TEST · Simulated Forecast delivery outage. No operational change.',
    'drill-clear': 'TEST · Simulated recovery received. This ends the notification drill only.',
}
LIVE = {'critical', 'held', 'warning', 'expiring', 'healthy'}


def api(path, *args):
    return json.loads(subprocess.check_output(['gh', 'api', path, *args]))


def missing(now):
    data = api(WORKFLOW + '?branch=production&event=workflow_dispatch&status=success&per_page=20')
    # Arm after commissioning. A drill cannot start or reset the deadline.
    titles = {'Forecast delivery ' + s for s in LIVE}
    beats = [datetime.fromisoformat(run['created_at']) for run in data['workflow_runs']
             if run['display_title'] in titles]
    return bool(beats) and max(beats) < now - timedelta(minutes=30)


def relay(state, now):
    if state == 'watchdog':
        if not missing(now):
            return
        state = 'missing'
    elif state not in LIVE | {'drill', 'drill-clear'}:
        raise ValueError('Unknown state')
    drill = state.startswith('drill')
    prefix = '<!-- forecast-' + ('test' if drill else 'live') + ' '
    marker = prefix + state + ' -->'
    pages = api(THREAD + '?per_page=100', '--paginate', '--slurp')
    comments = (item for page in reversed(pages) for item in reversed(page))
    previous = next((c['body'].splitlines()[0] for c in comments
                     if c['user']['login'] == 'github-actions[bot]' and c['body'].startswith(prefix)), None)
    if marker == previous or (state == 'healthy' and not previous):
        return
    api(THREAD, '-f', 'body=' + marker + '\n' + MESSAGES[state] + ' See #237.')


if __name__ == '__main__':
    relay(os.environ['STATE'], datetime.now(timezone.utc))
