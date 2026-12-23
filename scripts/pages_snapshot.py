"""Capture a complete verified Pages root, including operational forecast history."""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import quote
from urllib.request import urlopen
import hashlib
import json
import os
import re
import secrets
import subprocess
import sys
import time

from forecast.validator import validate_catalog_index, validate_health_report

URL = 'https://town-of-provincetown.github.io/data-catalog/'
REPO_ROOT = Path(__file__).resolve().parents[1]

CORE_REQUIRED_FILES = frozenset({
    'index.html',
    'data/catalog.json',
    'data/operational-health.json',
})

KNOWN_GENERATED_FILES = frozenset({
    'data/catalog.json',
    'data/health.json',
    'data/ledger.json',
    'data/matrix.json',
    'data/observations.json',
    'data/operational-health.json',
})


def _base_url():
    raw = os.environ.get('PAGES_URL')
    if raw:
        return raw.rstrip('/') + '/'
    return URL.rstrip('/') + '/'


def _validate_relpath(name, *, allow_staging=False):
    parts = name.split('/') if isinstance(name, str) else []
    if (
        not isinstance(name, str)
        or not name
        or name.startswith('/')
        or '\\' in name
        or '' in parts
        or '.' in parts
        or '..' in parts
        or (not allow_staging and parts[0] == 'staging')
    ):
        raise ValueError(f'Unsafe artifact path: {name}')


def fetch(name, *, allow_staging=True):
    _validate_relpath(name, allow_staging=allow_staging)
    # A rolling snapshot can span hundreds of immutable files. Retry the
    # failed GET only. Leave 404 handling, checksums and release guards intact.
    for attempt in range(4):
        nonce = f'{time.time_ns()}-{secrets.token_hex(4)}'
        try:
            with urlopen(_base_url() + quote(name) + f'?v={nonce}', timeout=30) as r:
                return r.read()
        except HTTPError as exc:
            if exc.code not in (502, 503, 504) or attempt == 3:
                raise
            exc.close()
        time.sleep(2 ** attempt + secrets.randbelow(1000) / 1000)


def files(root):
    root = Path(root)
    if not root.is_dir():
        raise FileNotFoundError(f'Missing snapshot directory: {root}')
    return sorted(p.relative_to(root).as_posix() for p in root.rglob('*') if p.is_file())


def _tracked_browser_files():
    tracked = subprocess.check_output(
        ['git', 'ls-tree', '-r', '--name-only', 'HEAD', 'browser'],
        text=True,
        cwd=REPO_ROOT,
    ).splitlines()
    result = set()
    for path in tracked:
        rel = path[len('browser/'):]
        if rel.startswith('data/forecasts/') or rel == 'staging' or rel.startswith('staging/'):
            continue
        result.add(rel)
    return result


def snapshot(root):
    root = Path(root)
    root.mkdir(parents=True, exist_ok=True)
    index = 'data/forecasts/index.json'
    before = fetch(index, allow_staging=False)

    for marker_name, pattern in (
        ('revision.txt', rb'[a-f0-9]{40}\n?'),
        ('publication.txt', rb'[A-Za-z0-9._-]+\n?'),
    ):
        try:
            payload = fetch(marker_name, allow_staging=False)
        except HTTPError as exc:
            if exc.code != 404:
                raise
        else:
            if not re.fullmatch(pattern, payload):
                raise ValueError(f'Invalid live {marker_name}')
            (root / marker_name).write_bytes(payload)

    required_names = set(CORE_REQUIRED_FILES)
    optional_names = (_tracked_browser_files() | set(KNOWN_GENERATED_FILES)) - required_names

    def save(n, *, allow_404=False):
        _validate_relpath(n, allow_staging=False)
        try:
            content = fetch(n, allow_staging=False)
        except HTTPError as exc:
            if allow_404 and exc.code == 404:
                print(f'Skipping unpublished browser file on live Pages (HTTP 404): {n}', file=sys.stderr)
                return
            raise
        dest = root / n
        dest.parent.mkdir(exist_ok=True, parents=True)
        dest.write_bytes(content)

    info = json.loads(before)
    validate_catalog_index(info)
    for dataset, item in info['datasets'].items():
        if not re.fullmatch(r'[a-z0-9.-]+', dataset) or dataset in ('.', '..') or '..' in dataset:
            raise ValueError(dataset)
        pointer = f'data/forecasts/latest/{dataset}.json'
        save(pointer, allow_404=False)
        data = json.loads((root / pointer).read_bytes())
        if item['current_run'] != data['current_run']:
            raise ValueError(dataset)
        previous_runs = data.get('previous_runs', [])
        if not isinstance(previous_runs, list):
            raise ValueError(dataset)
        for run in [data['current_run']] + [x['run_id'] for x in previous_runs]:
            if not isinstance(run, str) or not run or not run.isascii() or not run.isalnum():
                raise ValueError(run)
            prefix = f'data/forecasts/runs/{dataset}/{run}/'
            save(prefix + 'checksums.sha256', allow_404=False)
            for line in (root / prefix / 'checksums.sha256').read_text(encoding='utf-8').splitlines():
                parts = line.split(None, 1)
                if len(parts) != 2:
                    raise ValueError(f'Invalid checksum line in {prefix}checksums.sha256')
                required_names.add(prefix + parts[1])

    with ThreadPoolExecutor(6) as pool:
        list(pool.map(lambda n: save(n, allow_404=False), sorted(required_names)))
        list(pool.map(lambda n: save(n, allow_404=True), sorted(optional_names)))

    validate_health_report(json.loads((root / 'data/operational-health.json').read_bytes()))
    if before != fetch(index):
        raise ValueError('Concurrent refresh')
    (root / index).parent.mkdir(exist_ok=True, parents=True)
    (root / index).write_bytes(before)
    from forecast.snapshot import verify as verify_forecasts
    verify_forecasts(root / 'data/forecasts')


def digest(root):
    root = Path(root)
    if not root.is_dir():
        raise FileNotFoundError(f'Missing snapshot directory: {root}')
    return hashlib.sha256(
        json.dumps(
            {n: hashlib.sha256((root / n).read_bytes()).hexdigest() for n in files(root)},
            sort_keys=True,
        ).encode()
    ).hexdigest()


HEALTH = 'data/operational-health.json'


class PreviewHealthPending(ValueError):
    """Only the verified preview health report remains visible."""


def verify(root, *, retries=None, delay=None, preview=None):
    root = Path(root)
    max_attempts = int(os.environ.get('PAGES_VERIFY_RETRIES', '6')) if retries is None else retries
    wait_seconds = float(os.environ.get('PAGES_VERIFY_DELAY', '5')) if delay is None else delay
    pending = files(root)
    last_error = None
    for attempt in range(1, max(1, max_attempts) + 1):
        def compare(n):
            expected = (root / n).read_bytes()
            try:
                actual = fetch(n)
            except (HTTPError, URLError, TimeoutError, OSError) as exc:
                return n, f'Publication fetch failed ({n}): {exc}'
            if actual != expected:
                message = (f'Publication differs: {n} '
                           f'expected={hashlib.sha256(expected).hexdigest()} '
                           f'observed={hashlib.sha256(actual).hexdigest()}')
                if n == HEALTH and preview is not None and actual == (preview / n).read_bytes():
                    return n, PreviewHealthPending(message + ' (verified preview)')
                return n, message
            return None, None

        with ThreadPoolExecutor(6) as pool:
            results = list(pool.map(compare, pending))
        failures = [(n, msg) for n, msg in results if n is not None]
        if not failures:
            return
        pending = [n for n, _ in failures]
        last_error = failures[0][1]
        if len(failures) > 1:
            last_error = ' | '.join(str(msg) for _, msg in failures[:5])
        if attempt < max_attempts:
            time.sleep(wait_seconds)
    if isinstance(last_error, PreviewHealthPending):
        raise last_error
    raise ValueError(last_error)


def verify_production(root, preview):
    try:
        verify(root, preview=preview)
        return
    except PreviewHealthPending as exc:
        print(exc, file=sys.stderr)

    # Give only this run's verified preview a bounded propagation window.
    # A changed marker or unknown bytes must go back through the release guards.
    expected = (root / HEALTH).read_bytes()
    previous = (preview / HEALTH).read_bytes()
    marker = (root / 'publication.txt').read_bytes()
    for _ in range(18):
        time.sleep(5)
        if fetch('publication.txt') != marker:
            raise ValueError('Publication changed while waiting for health')
        observed = fetch(HEALTH)
        if observed == expected:
            # Re-read the whole package, including the marker and health.
            return verify(root)
        if observed != previous:
            raise ValueError(f'Unexpected health while waiting: {hashlib.sha256(observed).hexdigest()}')
    raise ValueError('Verified preview health still visible after 90 seconds')


if __name__ == '__main__':
    action, path = sys.argv[1:]
    root = Path(path)
    if action == 'capture':
        snapshot(root)
    elif action == 'verify-production':
        verify_production(root, root.with_name('preview'))
    elif action == 'verify':
        verify(root)
    elif action != 'digest':
        raise ValueError(action)
    print(digest(root))
