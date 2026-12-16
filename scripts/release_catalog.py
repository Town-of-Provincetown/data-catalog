"""Check candidate pointers and reject unsafe or stale forecast publications."""
import argparse
import json
import re
from datetime import datetime, timezone
from pathlib import Path

from forecast.timegrid import parse_utc
from forecast.validator import (
    validate_catalog_index,
    validate_manifest,
    validate_subset,
    verify_run_checksums,
)

DATASET_RE = re.compile(r'[a-z0-9.-]+')


def _require_within(path: Path, base: Path) -> Path:
    resolved = path.resolve()
    if not resolved.is_relative_to(base.resolve()):
        raise ValueError(f'Unsafe path: {path}')
    return resolved


def check(root, prior=None, now=None, allow_expired=False):
    root = Path(root)
    prior = Path(prior) if prior is not None else None
    now = now or datetime.now(timezone.utc)
    forecasts_root = root / 'data/forecasts'
    forecasts_resolved = forecasts_root.resolve()
    latest = forecasts_root / 'latest'
    index = json.loads((forecasts_root / 'index.json').read_bytes())
    validate_catalog_index(index)
    pointers = sorted(latest.glob('*.json'))
    if set(index['datasets']) != {p.stem for p in pointers}:
        raise ValueError('Incomplete forecast index')
    if not pointers:
        raise ValueError('Missing forecast pointers')
    if prior and not {p.name for p in (prior / 'data/forecasts/latest').glob('*.json')} <= {p.name for p in pointers}:
        raise ValueError('Dropped dataset')
    expired = []
    for pointer in pointers:
        info = json.loads(pointer.read_bytes())
        dataset = pointer.stem
        if not DATASET_RE.fullmatch(dataset) or dataset in ('.', '..') or '..' in dataset:
            raise ValueError('Invalid dataset reference')
        run = info.get('current_run')
        if (
            not isinstance(run, str)
            or not run
            or not run.isascii()
            or not run.isalnum()
            or info.get('dataset') != dataset
            or info.get('manifest_path') != f'runs/{dataset}/{run}/manifest.json'
        ):
            raise ValueError('Invalid dataset reference')
        if (
            index['datasets'][dataset]['current_run'] != run
            or index['datasets'][dataset].get('manifest_path') != info['manifest_path']
        ):
            raise ValueError('Index mismatch')
        folder = _require_within(forecasts_root / 'runs' / dataset / run, forecasts_resolved)
        previous_runs = info.get('previous_runs', [])
        if not isinstance(previous_runs, list):
            raise ValueError('Unsafe run')
        for item in previous_runs:
            past_run = item.get('run_id') if isinstance(item, dict) else None
            if not isinstance(past_run, str) or not past_run or not past_run.isascii() or not past_run.isalnum():
                raise ValueError('Unsafe run')
            past_folder = _require_within(folder.parent / past_run, forecasts_resolved)
            past_checked = verify_run_checksums(past_folder)
            past_manifest = json.loads((past_folder / 'manifest.json').read_bytes())
            validate_manifest(past_manifest)
            if past_manifest.get('synthetic') or past_manifest.get('data_kind') == 'simulation':
                raise ValueError('Synthetic forecast refused')
            if past_manifest['dataset'] != dataset or past_manifest['run_id'] != past_run:
                raise ValueError('Mixed dataset')
            past_expected = {'manifest.json', *(sub['path'] for sub in past_manifest['subsets'].values())}
            if set(past_checked) != past_expected:
                raise ValueError(f'Incomplete checksum coverage: {dataset}/{past_run}')
        checked = verify_run_checksums(folder)
        manifest = json.loads((folder / 'manifest.json').read_bytes())
        validate_manifest(manifest)
        if manifest.get('synthetic') or manifest.get('data_kind') == 'simulation':
            raise ValueError('Synthetic forecast refused')
        if manifest['dataset'] != dataset or manifest['run_id'] != run:
            raise ValueError('Mixed dataset')
        expected_files = {'manifest.json', *(item['path'] for item in manifest['subsets'].values())}
        if set(checked) != expected_files:
            raise ValueError(f'Incomplete checksum coverage: {dataset}/{run}')
        for item in manifest['subsets'].values():
            subset_path = _require_within(folder / item['path'], folder)
            validate_subset(json.loads(subset_path.read_bytes()), manifest)
        if not allow_expired and parse_utc(manifest['expires_at']) <= now:
            expired.append(dataset)
        if prior:
            old = prior / 'data/forecasts'
            previous = old / 'latest' / pointer.name
            if previous.exists():
                prev = json.loads(previous.read_bytes())['current_run']
                if prev > run:
                    raise ValueError(f'Newer dataset already served: {dataset}')
                if prev == run and (old / 'runs' / dataset / run / 'checksums.sha256').read_bytes() != (folder / 'checksums.sha256').read_bytes():
                    raise ValueError(f'Mutated run: {dataset}')
    if expired:
        raise ValueError('Expired: ' + ', '.join(expired))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        '--allow-expired-baseline',
        action='store_true',
        help='Skip wall-clock expiry check for baseline code deploys while enforcing all integrity, monotonicity, and immutability rules.',
    )
    parser.add_argument('root', type=Path)
    parser.add_argument('prior', type=Path, nargs='?')
    args = parser.parse_args(argv)
    check(args.root, args.prior, allow_expired=args.allow_expired_baseline)


if __name__ == '__main__':
    main()
