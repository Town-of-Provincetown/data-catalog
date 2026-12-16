"""Pin an isolated refresh by immutable artifact digest, keeping V1 and test fixtures intact."""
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
        or run['head_branch'] not in ('staging', 'production')
        or run['event'] not in ('workflow_dispatch', 'schedule')
        or run['head_repository']['full_name'] != REPO
        or run['conclusion'] != 'success'
    ):
        raise ValueError('Expected a successful Town staging or production refresh')
    expected = f"candidate-{run['id']}-{run['run_attempt']}"
    items = json.loads(api(f"runs/{run['id']}/artifacts"))['artifacts']
    artifact, = [a for a in items if a['name'] == expected and not a['expired']]
    return dict(run=run['id'], sha=run['head_sha'], id=artifact['id'], digest=artifact['digest'])


def unpack(raw, digest, out):
    if 'sha256:' + hashlib.sha256(raw).hexdigest() != digest:
        raise ValueError("Candidate digest changed")
    with ZipFile(io.BytesIO(raw)) as archive:
        for item in archive.infolist():
            name = item.filename
            if name.startswith('forecasts/') or name == 'operational-health.json':
                if item.is_dir():
                    continue
                if (
                    name.startswith('/')
                    or '\\' in name
                    or '..' in Path(name).parts
                    or not name.endswith(('.json', '/checksums.sha256'))
                ):
                    raise ValueError("Unexpected archive path")
                archive.extract(item, out)


def prepare(pin, browser):
    if identify(pin['run']) != pin:
        raise ValueError("Refresh was replaced or rerun")
    with tempfile.TemporaryDirectory() as temp:
        tmp = Path(temp)
        incoming = tmp / 'raw'
        unpack(api(f"artifacts/{int(pin['id'])}/zip"), pin['digest'], incoming)
        health = json.loads((incoming / 'operational-health.json').read_bytes())
        validate_health_report(health)
        if health['summary']['fresh'] != health['summary']['total_feeds']:
            raise ValueError('Stale or missing feeds in proposed snapshot')
        if health['simulated_outage']:
            raise ValueError('Cannot publish outage fixtures')
        verified = tmp / 'validated'
        stage(incoming, verified)
        restore(verified, browser / 'data')
        check(browser)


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
