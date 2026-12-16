"""Pin an isolated refresh by immutable artifact digest, keeping V1 and test fixtures intact."""
from datetime import datetime, timezone
from pathlib import Path
import hashlib
import io
import json
import shutil
import subprocess
import sys
import tempfile
from zipfile import ZipFile

from forecast.snapshot import restore, stage
from forecast.timegrid import parse_utc
from forecast.validator import validate_health_report
from scripts.release_catalog import check

PIN = Path("forecast/release-candidate.json")
REPO = "Town-of-Provincetown/data-catalog"


def api(path):
    return subprocess.check_output(["gh", "api", f"repos/{REPO}/actions/{path}"])


def identify(run_id):
    run = json.loads(api(f"runs/{int(run_id)}"))
    if (
        run['path'] != '.github/workflows/forecast-refresh.yml'
        or run['head_branch'] != 'production'
        or run['event'] not in ('workflow_dispatch', 'schedule')
        or run['head_repository']['full_name'] != REPO
        or run['conclusion'] != 'success'
    ):
        raise ValueError('Expected a successful Town production refresh')
    expected = f"candidate-{run['id']}-{run['run_attempt']}"
    items = json.loads(api(f"runs/{run['id']}/artifacts"))['artifacts']
    artifact, = [a for a in items if a['name'] == expected and not a['expired']]
    return dict(run=run['id'], sha=run['head_sha'], id=artifact['id'], digest=artifact['digest'])


def unpack(raw, digest, out):
    if 'sha256:' + hashlib.sha256(raw).hexdigest() != digest:
        raise ValueError("Candidate digest changed")
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    out_resolved = out.resolve()
    seen = set()
    written = set()
    with ZipFile(io.BytesIO(raw)) as archive:
        for item in archive.infolist():
            name = item.filename
            if name in seen:
                raise ValueError(f"Duplicate archive entry: {name}")
            seen.add(name)
            if (
                not name
                or name.startswith('/')
                or '\\' in name
                or '..' in Path(name).parts
                or '.' in name.split('/')
            ):
                raise ValueError("Unexpected archive path")
            if name.startswith('forecasts/') or name == 'operational-health.json':
                if item.is_dir():
                    continue
                if not name.endswith(('.json', '/checksums.sha256')):
                    raise ValueError("Unexpected archive path")
                dest = (out / name).resolve()
                if not dest.is_relative_to(out_resolved):
                    raise ValueError("Unexpected archive path")
                if dest in written:
                    raise ValueError(f"Duplicate archive entry: {name}")
                written.add(dest)
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_bytes(archive.read(item))


def prepare(pin, browser):
    browser = Path(browser)
    if identify(pin['run']) != pin:
        raise ValueError("Refresh was replaced or rerun")
    with tempfile.TemporaryDirectory() as temp:
        tmp = Path(temp)
        incoming = tmp / 'raw'
        unpack(api(f"artifacts/{int(pin['id'])}/zip"), pin['digest'], incoming)
        health = json.loads((incoming / 'operational-health.json').read_bytes())
        validate_health_report(health)
        total_feeds = health['summary']['total_feeds']
        feeds = health.get('feeds')
        if (
            total_feeds <= 0
            or health['summary']['fresh'] != total_feeds
            or any(health['summary'].get(k, 0) != 0 for k in ('stale', 'provider_failure', 'missing_data', 'overdue'))
            or not isinstance(feeds, dict)
            or len(feeds) != total_feeds
        ):
            raise ValueError('Stale or missing feeds in proposed snapshot')
        if health.get('simulated_outage') is not False:
            raise ValueError('Cannot publish outage fixtures')
        now = datetime.now(timezone.utc)
        for feed_id, feed in feeds.items():
            expires_at = feed.get('expires_at') if isinstance(feed, dict) else None
            if (
                not isinstance(feed, dict)
                or feed.get('status') != 'fresh'
                or not isinstance(expires_at, str)
                or parse_utc(expires_at) <= now
            ):
                raise ValueError(f'Stale or expired feed in proposed snapshot: {feed_id}')
        validated_browser = tmp / 'validated'
        verified = validated_browser / 'data'
        stage(incoming, verified)
        check(validated_browser)
        restore(verified, browser / 'data')


if __name__ == '__main__':
    if len(sys.argv) == 3 and sys.argv[1] == 'pin':
        pin = identify(sys.argv[2])
        with tempfile.TemporaryDirectory() as temp:
            out = Path(temp) / 'browser'
            shutil.copytree('browser', out)
            prepare(pin, out)
        PIN.write_text(json.dumps(pin, indent=2) + '\n', encoding='utf-8')
    elif sys.argv[1:] == ['apply']:
        if PIN.exists():
            prepare(json.loads(PIN.read_bytes()), Path('browser'))
    else:
        raise SystemExit('Use pin RUN_ID or apply')
