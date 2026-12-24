"""Publish only reviewed agency evidence, outside the as-issued edition namespace."""
import argparse
from datetime import date, timedelta
import json
from pathlib import Path

from .history_archive import Bucket, digest, encode
from .history_stations import SERIES
from .timegrid import parse_utc

SOURCES = (
    '55f442ee62f54a3d856b507e9b64c17d7df8e38b371e9b0e692a84ff4a96c993',
    'b0a30bad64df849946bd4ae585e6782d2a429e4676f7975b3df7b390e82cd328',
)
ORIGIN = dict(version=1, source='agency-backfill', publication_verified=False)


def split(doc):
    if (any(doc.get(k) != v for k, v in ORIGIN.items()) or doc['publication_verified'] is not False
            or doc['days'] not in (1, 2) or set(doc['series']) != set(SERIES)):
        raise ValueError('Unexpected agency evidence')
    start = date.fromisoformat(doc['day'])
    days = [(start + timedelta(days=n)).isoformat() for n in range(doc['days'])]
    grouped = {day: {} for day in days}
    for key, series in doc['series'].items():
        _, station, kind, credit, _ = SERIES[key]
        if (series['station'], series['kind'], series['attribution']) != (station, kind, credit):
            raise ValueError('Unexpected station metadata')
        for day in days:
            grouped[day][key] = dict(series, points=[])
        last = None
        for point in series['points']:
            t = parse_utc(point['valid_at'])
            label = t.date().isoformat()
            if (label not in grouped or (last and t <= last)
                    or (kind == 'forecast' and t < parse_utc(series['issued_at']))
                    or (kind == 'observation' and t > parse_utc(series['retrieved_at']))):
                raise ValueError('Invalid sample time')
            grouped[label][key]['points'].append(point)
            last = t
    return grouped


def build(folder):
    objects, days = {}, {}
    for sha in SOURCES:
        raw = (folder / (sha + '.json')).read_bytes()
        if digest(raw) != sha:
            raise ValueError('Unreviewed bytes')
        for day, series in split(json.loads(raw)).items():
            if day in days:
                raise ValueError('Overlapping agency days')
            body = encode(dict(ORIGIN, day=day, days=1, series=series, input_sha256=sha))
            objects[digest(body)] = body
            days[day] = dict(sha256=digest(body), bytes=len(body))
    return encode(dict(ORIGIN, days=days)), objects


def publish(index, objects, backup, primary):
    if digest(index) != APPROVED or backup.name == primary.name:
        raise ValueError('Unapproved index or recovery configuration')
    for store in (backup, primary):
        for row in json.loads(index)['days'].values():
            body = objects[row['sha256']]
            if digest(body) != row['sha256'] or len(body) != row['bytes']:
                raise ValueError('Corrupt day')
            store.put('v1/objects/' + row['sha256'], body)
        store.put('v1/objects/' + APPROVED, index)


APPROVED = '23cdfef0a8b9be3272bbffb4746d70c525976f6a41acc3f0afb6eafa1bb1da76'

if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('folder', type=Path)
    parser.add_argument('--publish', action='store_true')
    args = parser.parse_args()
    index, objects = build(args.folder)
    print(digest(index), index.decode())
    if args.publish:
        publish(index, objects, Bucket('HISTORY_BACKUP'), Bucket('HISTORY_PRIMARY'))
