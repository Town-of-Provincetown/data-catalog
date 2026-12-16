"""Check candidate pointers and reject unsafe or stale forecast publications."""
import argparse
import json
from datetime import datetime, timezone
from pathlib import Path

from forecast.timegrid import parse_utc
from forecast.validator import (
    validate_catalog_index,
    validate_manifest,
    validate_subset,
    verify_run_checksums,
)


def check(root, prior=None, now=None, allow_expired=False):
    root = Path(root)
    prior = Path(prior) if prior is not None else None
    now = now or datetime.now(timezone.utc)
    latest = root / 'data/forecasts/latest'
    index = json.loads((latest.parent / 'index.json').read_bytes())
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
        run = info['current_run']
        if not run.isalnum() or info['dataset'] != dataset or info['manifest_path'] != f'runs/{dataset}/{run}/manifest.json':
            raise ValueError('Invalid dataset reference')
        if index['datasets'][dataset]['current_run'] != run:
            raise ValueError('Index mismatch')
        folder = latest.parent / 'runs' / dataset / run
        for item in info.get('previous_runs', []):
            if not item['run_id'].isalnum():
                raise ValueError('Unsafe run')
            verify_run_checksums(folder.parent / item['run_id'])
        verify_run_checksums(folder)
        manifest = json.loads((folder / 'manifest.json').read_bytes())
        validate_manifest(manifest)
        if manifest['dataset'] != dataset or manifest['run_id'] != run:
            raise ValueError('Mixed dataset')
        for item in manifest['subsets'].values():
            validate_subset(json.loads((folder / item['path']).read_bytes()), manifest)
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
