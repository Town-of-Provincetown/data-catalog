"""Stage one or two completed UTC station days or inventory public model evidence. No writes to services."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
from hashlib import sha256
import json
from pathlib import Path
import re

from .history_stations import capture
from .public_monitor import (
    ROOT, SPATIAL, REGION_ORDER, LAYER_CONFIG, check, download, fetch, forecast,
    index_snapshot, read, rolling_manifest, rolling_pack,
)
from .timegrid import format_utc, parse_utc


def inventory_run(get, dataset, run, path):
    check(re.fullmatch(r'\d{8}T\d{4}Z', run))
    base = f'runs/{dataset}/{run}/'
    check(path == base + 'manifest.json')
    raw = download(get, ROOT + path)
    doc = json.loads(raw)
    forecast(doc)
    _, layer, model = dataset.split('.')
    check(doc['dataset'] == dataset and doc['layer'] == layer and doc['model_id'] == model)
    check(doc['run_id'] == run == parse_utc(doc['run_time']).strftime('%Y%m%dT%H%MZ'))
    check(set(doc['subsets']) == set(REGION_ORDER))
    check(doc['completeness']['complete'] and not doc['completeness']['mixed_runs'])
    for region in REGION_ORDER:
        record = doc['subsets'][region]
        check(record['path'] == layer + '/' + region + '.json')
        check(re.fullmatch('[a-f0-9]{64}', record['sha256']))
        blob = download(get, ROOT + base + record['path'], record['sha256'])
        check(len(blob) == record['bytes'])
        subset = json.loads(blob)
        forecast(subset)
        check(subset['region'] == region and subset['coverage']['status'] == record['status'])
        check(all(doc[key] == subset[key] for key in (
            'dataset', 'layer', 'model_id', 'run_id', 'run_time',
            'issued_at', 'expires_at', 'units', 'valid_times')))
    return dict(dataset=dataset, run_id=run, issued_at=doc['issued_at'],
                manifest_sha256=sha256(raw).hexdigest(),
                subsets={key: val['sha256'] for key, val in doc['subsets'].items()})


def inventory(get=fetch):
    start = index_snapshot(get)
    current = rolling_manifest(get, start)
    entries = start['doc']['datasets']
    check(set(entries) == set(current['doc']['runs']))
    tasks = []
    for dataset, entry in sorted(entries.items()):
        tasks.append((dataset, entry['current_run'], entry['manifest_path']))
        prior = entry['previous_runs']
        check(len(prior) <= 5)
        tasks.extend((dataset, item['run_id'], item['manifest_path']) for item in prior)
    check(len(set(tasks)) == len(tasks))
    with ThreadPoolExecutor(max_workers=5) as pool:
        runs = list(pool.map(lambda args: inventory_run(get, *args), tasks))
    for layer, cfg in LAYER_CONFIG.items():
        rolling_pack(get, current, layer, cfg, start)
    pointer = current['pointer']
    previous = pointer.get('previous_sha256')
    if previous:
        check(re.fullmatch('[a-f0-9]{64}', previous))
        base = SPATIAL + 'editions/' + previous + '/'
        doc = read(get, base + 'manifest.json', previous)
        check(set(doc['runs']) == set(entries))
        for layer, cfg in LAYER_CONFIG.items():
            rolling_pack(get, dict(doc=doc, base=base), layer, cfg, {})
    check(index_snapshot(get)['digest'] == start['digest'])
    check(read(get, SPATIAL + 'latest.json') == pointer)
    return dict(retrieved_at=format_utc(datetime.now(timezone.utc)),
                index_sha256=start['digest'], runs=runs, spatial=pointer)


def stage(folder, data):
    raw = json.dumps(data, allow_nan=False, separators=(',', ':'), sort_keys=True).encode()
    path = folder / (sha256(raw).hexdigest() + '.json')
    try:
        with path.open('xb') as out:
            out.write(raw)
    except FileExistsError:
        check(path.read_bytes() == raw)
    return path


def coverage(data, day, days):
    """Describe exact agency samples without inferring a regular cadence."""
    result = {}
    for offset in range(days):
        label = (day + timedelta(days=offset)).isoformat()
        result[label] = {}
        for key, entry in data.items():
            rows = [p for p in entry['points'] if p['valid_at'][:10] == label]
            valid = [p['valid_at'] for p in rows if p['value'] is not None]
            gaps = [(parse_utc(b) - parse_utc(a)).total_seconds()
                    for a, b in zip(valid, valid[1:])]
            result[label][key] = dict(
                count=len(valid), rejected=len(rows)-len(valid),
                first=valid[0] if valid else None, last=valid[-1] if valid else None,
                longest_spacing_seconds=max(gaps, default=None))
    return result


def station_report(dest, day, days, data):
    daily = coverage(data, day, days)
    counts = {key: sum(row[key]['count'] for row in daily.values()) for key in data}
    if not any(counts.values()):
        raise ValueError('No source returned historical points')
    origin = dict(version=1, source='agency-backfill', publication_verified=False,
                  day=day.isoformat(), days=days)
    file = stage(dest, dict(origin, series=data))
    report = dict(origin, stations_sha256=file.stem,
                  counts=counts, coverage=daily)
    return file, stage(dest, report), counts


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument('--day', type=date.fromisoformat)
    group.add_argument('--models', action='store_true')
    parser.add_argument('--days', type=int, choices=(1, 2), default=1,
                        help='Completed UTC days beginning at --day (default 1)')
    parser.add_argument('output', type=Path)
    args = parser.parse_args()
    if args.models and args.days != 1:
        parser.error('--days requires --day')
    dest = args.output.resolve()
    if Path(__file__).resolve().parents[1] in [dest, *dest.parents]:
        parser.error('Use a staging directory outside the checkout')
    dest.mkdir(parents=True, exist_ok=True)
    if args.models:
        report = inventory()
        print(len(report['runs']), 'verified run directories')
        print(stage(dest, report))
    else:
        data = capture(day=args.day, days=args.days)
        file, report, counts = station_report(dest, args.day, args.days, data)
        print(file)
        print(counts)
        print(report)


if __name__ == '__main__':
    main()
