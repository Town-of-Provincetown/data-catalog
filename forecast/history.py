"""Offline, synthetic-only historical contract for Tools #49. No archive writes."""
from datetime import timedelta
from hashlib import sha256
import json
import math
import re

from .timegrid import parse_utc

# Pin series identity, provenance and vertical reference together.
SERIES = {
    'water.observed': ('observation', 'PVHM3', None, 'fixture-pvhm3', 'ft', 'MLLW'),
    'forecast.wind.gfs': ('forecast', None, 'harbor', 'fixture-gfs', 'kt', None),
}
META = {'dataset', 'station', 'extent', 'kind', 'issued_at', 'valid_at', 'quality', 'source'}


def require(condition):
    if not condition:
        raise ValueError('Unsupported history fixture')


def utc(stamp):
    require(isinstance(stamp, str) and re.fullmatch(r'\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ', stamp))
    return parse_utc(stamp)


def decode(raw, limit):
    require(isinstance(raw, bytes) and len(raw) <= limit)
    doc = json.loads(raw.decode('utf-8'))
    require(type(doc) is dict and type(doc.get('schema_version')) is int
            and doc['schema_version'] == 1 and doc.get('synthetic') is True)
    return doc


def series(row):
    require(type(row) is dict and isinstance(row.get('dataset'), str) and row['dataset'] in SERIES)
    fields = SERIES[row['dataset']]
    require((row.get('station'), row.get('extent')) == fields[1:3])
    return fields


def verify_index(raw):
    """Validate all identities before allowing any object reads."""
    doc = decode(raw, 256 * 1024)
    require(set(doc) == {'schema_version', 'synthetic', 'generated_at', 'records', 'gaps'})
    generated = utc(doc['generated_at'])
    records, gaps = doc['records'], doc['gaps']
    require(type(records) is list and len(records) <= 512 and type(gaps) is list and len(gaps) <= 128)
    intervals = {name: [] for name in SERIES}
    for gap in gaps:
        series(gap)
        require(set(gap) == {'dataset', 'station', 'extent', 'reason', 'start', 'end'})
        require(gap['reason'] in ('expired', 'missing'))
        start, end = utc(gap['start']), utc(gap['end'])
        previous = intervals[gap['dataset']]
        require(start < end <= generated and all(end <= a or start >= b for a, b in previous))
        previous.append((start, end))
    seen = set()
    for row in records:
        kind, _, _, source, _, _ = series(row)
        require(set(row) == META | {'sha256'})
        require((row['kind'], row['source'], row['quality']) == (kind, source, 'synthetic'))
        require(isinstance(row['sha256'], str) and re.fullmatch('[a-f0-9]{64}', row['sha256']))
        valid = utc(row['valid_at'])
        require(valid <= generated and not any(a <= valid < b for a, b in intervals[row['dataset']]))
        if kind == 'observation':
            require(row['issued_at'] is None)
        else:
            require(utc(row['issued_at']) <= valid)
        key = (row['dataset'], valid, row['issued_at'])
        require(key not in seen)
        seen.add(key)
    return doc


def query(raw, read, dataset, start, end, *, issued_at=None):
    """Read a pinned index. Omitted issuance returns every matching version."""
    require(dataset in SERIES and timedelta() < utc(end) - utc(start) <= timedelta(days=1))
    if issued_at is not None:
        require(SERIES[dataset][0] == 'forecast')
        utc(issued_at)
    doc = verify_index(raw)
    records = []
    for row in doc['records']:
        if row['dataset'] != dataset or not start <= row['valid_at'] < end:
            continue
        if issued_at is not None and row['issued_at'] != issued_at:
            continue
        digest = row['sha256']
        blob = read('objects/' + digest + '.json')
        require(type(blob) is bytes and len(blob) <= 16384 and sha256(blob).hexdigest() == digest)
        point = decode(blob, 16384)
        require(set(point) == META | {'schema_version', 'synthetic', 'units', 'datum', 'value'})
        require(all(point[k] == row[k] for k in META))
        require((point['units'], point['datum']) == SERIES[dataset][-2:])
        value = point['value']
        require(type(value) in (float, int) and -999 < value < 999 and math.isfinite(value))
        records.append(point)
    gaps = [dict(g, start=max(g['start'], start), end=min(g['end'], end)) for g in doc['gaps']
            if g['dataset'] == dataset and g['start'] < end and g['end'] > start]
    return {'synthetic': True, 'index_sha256': sha256(raw).hexdigest(),
            'records': sorted(records, key=lambda r: (r['valid_at'], r['issued_at'])),
            'gaps': sorted(gaps, key=lambda g: g['start'])}
