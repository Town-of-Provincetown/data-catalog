"""Stage reviewed monthly USGS and CO-OPS responses as exact UTC days."""
import argparse
from collections import defaultdict
from datetime import timedelta
import json
from pathlib import Path

from .history_archive import digest, encode
from .history_backfill import station_report
from .history_stations import SERIES, requests, series, build_continuous_url, parse_iso_utc
from .timegrid import format_utc, parse_utc

START = parse_utc('2025-03-01T00:00:00Z')
STOP = parse_utc('2026-12-07T00:00:00Z')
DAY = timedelta(days=1)


def unpack(path, expected):
    url, retrieved, doc = json.loads(path.read_bytes())
    if (url != expected or doc.get('synthetic') or doc.get('error')
            or any(link.get('rel') == 'next' for link in doc.get('links', []))):
        raise ValueError('Unexpected or incomplete agency response')
    return url, parse_utc(retrieved), doc


def partition(doc, key, start, end):
    """Exclude the inclusive USGS midnight boundary. Reject overlapping samples."""
    grouped = defaultdict(list)
    seen = set()
    gauge = key == 'usgs'
    for row in doc['features' if gauge else 'predictions']:
        t = parse_iso_utc(row['properties']['time'] if gauge else row['t'].replace(' ', 'T') + ':00Z')
        if t == end and gauge:
            continue
        if row.get('synthetic') or t in seen or not start <= t < end:
            raise ValueError('Invalid monthly sample')
        seen.add(t)
        grouped[t.date()].append(row)
    return grouped


def stage(raw, output):
    output.mkdir(parents=True, exist_ok=True)
    # Reuse the last rolling evidence without making repeated historical probes.
    prior = requests(STOP, STOP + 7*DAY, STOP + 7*DAY)
    rolling = {key: unpack(raw / (key+'-7.json'), prior[key]) for key in ('nwps','kpvc')}
    first_gauge = min(parse_utc(row['validTime']) for row in rolling['nwps'][2]['observed']['data'])
    sources = []
    start = START
    while start < STOP:
        end = min((start + 32*DAY).replace(day=1), STOP)
        urls = requests(start, end, end-DAY)
        urls['usgs'] = build_continuous_url(format_utc(start), format_utc(end), limit=10000)
        batches = {}
        for key in ('coops', 'usgs'):
            url, stamp, doc = unpack(raw / f'{key}{start:%Y%m}.json', urls[key])
            batches[key] = url, stamp, partition(doc, key, start, end)
        while start < end:
            samples = {}
            for label, config in SERIES.items():
                key = config[0]
                if key in rolling:
                    url, stamp, doc = rolling[key]
                    if key == 'kpvc' or start + DAY <= first_gauge:
                        doc = None
                else:
                    url, stamp, groups = batches[key]
                    rows = groups[start.date()]
                    doc = {'features' if key == 'usgs' else 'predictions': rows}
                result = series(config, url, doc, start, start+DAY, start+DAY, stamp)
                if key in batches and len(result['points']) != len(rows):
                    raise ValueError(f'Unverified {label} samples on {start.date()}')
                samples[label] = result
            if [p['valid_at'] for p in samples['water.astronomical']['points'] if p['value'] is not None] != [
                    format_utc(start + timedelta(minutes=6*i)) for i in range(240)]:
                raise ValueError('Incomplete tide day')
            file, _, _ = station_report(output, start.date(), 1, samples)
            sources.append(file.stem)
            start += DAY
    manifest = encode(sources)
    (output/'months.json').write_bytes(manifest)
    return digest(manifest)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('raw', type=Path)
    parser.add_argument('output', type=Path)
    args = parser.parse_args()
    if Path(__file__).resolve().parents[1] in [args.output.resolve(), *args.output.resolve().parents]:
        parser.error('Stage results outside the checkout')
    print(stage(args.raw, args.output))
