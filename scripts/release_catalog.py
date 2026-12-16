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


def _validate_subset_relpath(rel_path) -> str:
    if not isinstance(rel_path, str) or not rel_path or rel_path.startswith('/') or '\\' in rel_path:
        raise ValueError(f'Unsafe subset path: {rel_path!r}')
    parts = rel_path.split('/')
    if any(part in ('', '.', '..') for part in parts):
        raise ValueError(f'Unsafe subset path: {rel_path!r}')
    return rel_path


def _require_within(path: Path, base: Path) -> Path:
    base_resolved = base.resolve()
    resolved = path.resolve()
    if not resolved.is_relative_to(base_resolved):
        raise ValueError(f'Unsafe path: {path}')
    try:
        rel = path.relative_to(base)
    except ValueError:
        raise ValueError(f'Unsafe path: {path}') from None
    cur = base
    for part in rel.parts:
        if part in ('', '.', '..'):
            raise ValueError(f'Unsafe path: {path}')
        cur = cur / part
        if cur.is_symlink():
            raise ValueError(f'Symlink refused: {cur}')
    return resolved


def _read_checksum_map(checksums_path: Path) -> dict[str, str]:
    mapping: dict[str, str] = {}
    for raw_line in checksums_path.read_text(encoding='utf-8').splitlines():
        line = raw_line.strip()
        if not line:
            continue
        digest_hex, rel_path = line.split('  ', 1)
        mapping[rel_path] = digest_hex
    return mapping


def check(root, prior=None, now=None, allow_expired=False):
    root = Path(root)
    prior = Path(prior) if prior is not None else None
    now = now or datetime.now(timezone.utc)
    forecasts_root = root / 'data/forecasts'
    _require_within(forecasts_root, root)
    index_path = _require_within(forecasts_root / 'index.json', forecasts_root)
    index = json.loads(index_path.read_bytes())
    validate_catalog_index(index)
    latest = forecasts_root / 'latest'
    _require_within(latest, forecasts_root)
    pointers = sorted(latest.glob('*.json'))
    if set(index['datasets']) != {p.stem for p in pointers}:
        raise ValueError('Incomplete forecast index')
    if not pointers:
        raise ValueError('Missing forecast pointers')
    if prior:
        prior_forecasts = prior / 'data/forecasts'
        _require_within(prior_forecasts, prior)
        prior_latest = prior_forecasts / 'latest'
        _require_within(prior_latest, prior_forecasts)
        if not {p.name for p in prior_latest.glob('*.json')} <= {p.name for p in pointers}:
            raise ValueError('Dropped dataset')
    expired = []
    for pointer in pointers:
        pointer_resolved = _require_within(pointer, forecasts_root)
        info = json.loads(pointer_resolved.read_bytes())
        dataset = pointer.stem
        if not DATASET_RE.fullmatch(dataset) or dataset in ('.', '..') or '..' in dataset:
            raise ValueError('Invalid dataset reference')
        entry = index['datasets'][dataset]
        if entry.get('synthetic') or entry.get('data_kind') != 'forecast':
            raise ValueError(f'Non-forecast dataset refused: {dataset}')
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
            entry['current_run'] != run
            or entry.get('manifest_path') != info['manifest_path']
        ):
            raise ValueError('Index mismatch')
        folder = _require_within(forecasts_root / 'runs' / dataset / run, forecasts_root)
        previous_runs = info.get('previous_runs', [])
        if not isinstance(previous_runs, list):
            raise ValueError('Unsafe run')
        for item in previous_runs:
            past_run = item.get('run_id') if isinstance(item, dict) else None
            if not isinstance(past_run, str) or not past_run or not past_run.isascii() or not past_run.isalnum():
                raise ValueError('Unsafe run')
            past_folder = _require_within(forecasts_root / 'runs' / dataset / past_run, forecasts_root)
            past_cs_path = _require_within(past_folder / 'checksums.sha256', past_folder)
            past_manifest_path = _require_within(past_folder / 'manifest.json', past_folder)
            past_checked = verify_run_checksums(past_folder)
            past_manifest = json.loads(past_manifest_path.read_bytes())
            validate_manifest(past_manifest)
            if past_manifest.get('synthetic') or past_manifest.get('data_kind') != 'forecast':
                raise ValueError('Non-forecast or synthetic forecast refused')
            if past_manifest['dataset'] != dataset or past_manifest['run_id'] != past_run:
                raise ValueError('Mixed dataset')
            past_subset_paths = [_validate_subset_relpath(sub['path']) for sub in past_manifest['subsets'].values()]
            if len(past_subset_paths) != len(set(past_subset_paths)):
                raise ValueError(f'Duplicate subset path: {dataset}/{past_run}')
            past_expected = {'manifest.json', *past_subset_paths}
            if len(past_checked) != len(past_expected) or set(past_checked) != past_expected:
                raise ValueError(f'Incomplete checksum coverage: {dataset}/{past_run}')
            past_checksums = _read_checksum_map(past_cs_path)
            for sub in past_manifest['subsets'].values():
                _require_within(past_folder / sub['path'], past_folder)
                if 'sha256' in sub and past_checksums.get(sub['path']) != sub['sha256']:
                    raise ValueError(f'Subset sha256 mismatch: {dataset}/{past_run}/{sub["path"]}')
        cs_path = _require_within(folder / 'checksums.sha256', folder)
        manifest_path = _require_within(folder / 'manifest.json', folder)
        checked = verify_run_checksums(folder)
        manifest = json.loads(manifest_path.read_bytes())
        validate_manifest(manifest)
        if manifest.get('synthetic') or manifest.get('data_kind') != 'forecast':
            raise ValueError('Non-forecast or synthetic forecast refused')
        if manifest['dataset'] != dataset or manifest['run_id'] != run:
            raise ValueError('Mixed dataset')
        subset_paths = [_validate_subset_relpath(item['path']) for item in manifest['subsets'].values()]
        if len(subset_paths) != len(set(subset_paths)):
            raise ValueError(f'Duplicate subset path: {dataset}/{run}')
        expected_files = {'manifest.json', *subset_paths}
        if len(checked) != len(expected_files) or set(checked) != expected_files:
            raise ValueError(f'Incomplete checksum coverage: {dataset}/{run}')
        checksum_map = _read_checksum_map(cs_path)
        for item in manifest['subsets'].values():
            subset_path = _require_within(folder / item['path'], folder)
            if 'sha256' in item and checksum_map.get(item['path']) != item['sha256']:
                raise ValueError(f'Subset sha256 mismatch: {dataset}/{run}/{item["path"]}')
            subset = json.loads(subset_path.read_bytes())
            if subset.get('synthetic') or subset.get('data_kind') != 'forecast':
                raise ValueError('Non-forecast or synthetic subset refused')
            validate_subset(subset, manifest)
        if not allow_expired and parse_utc(manifest['expires_at']) <= now:
            expired.append(dataset)
        if prior:
            old = prior / 'data/forecasts'
            previous = old / 'latest' / pointer.name
            if previous.exists() or previous.is_symlink():
                previous_resolved = _require_within(previous, old)
                prev = json.loads(previous_resolved.read_bytes())['current_run']
                if prev > run:
                    raise ValueError(f'Newer dataset already served: {dataset}')
                if prev == run:
                    old_cs = _require_within(old / 'runs' / dataset / run / 'checksums.sha256', old)
                    if old_cs.read_bytes() != cs_path.read_bytes():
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
