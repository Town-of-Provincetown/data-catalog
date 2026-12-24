"""Publish only reviewed agency evidence, outside the as-issued edition namespace."""
import argparse
from datetime import date, timedelta
import json
from pathlib import Path

from .history_archive import Bucket, digest, encode
from .history_stations import SERIES
from .timegrid import parse_utc

SOURCES = (
    'f9a8ce36db0cfb4588975c5d91f2632bd3fb53f8695838db36a9fe08791ca95f',
    'ce0e68b245719ae73b976cfcacd7a790c5e78ef19379e1073264f27e42958c06',
    'c245d22a107fa474f6df9270f6d4987f935c84ae5ea32d0ad9d1ba47969ece5b',
    '7ce837c438cc090a8fea67f21d7d5d1cfba6fba43b3100b38b20080359845145',
    '99ac5148b867092b9cc951ca4a09bf60ba1519746047b5e9c1b0e1a9ecbe6d53',
    'e66395db625bfc363f192e7732f70588e1a1aea029cf8808218799fa9fd04ca1',
    '22054adc29da357375a69c16f88661a8d2d6d76755f550b0e1bcbf04013f3c83',
    '1d28f5e7f44cdc2c5e881f3d845c45384a6672c66a25ae857aac0da271e3f3f9',
    '1d2f098c50f30ad2f50bc813cea3a503864048906f56e68e64b3dc95b7608c42',
    '10d8ce148270b42c309c75157deb91309250165587dba5c5d3059a1a5a8fa7b4',
    '97eb50ccd0aec4131200620cb13e812feb0f4af89a9ee4ea20741495c0425034',
    'a81753ae43383f5dc8b2d42062cd7f9ae6587893084ca656c7e2db6c6d37200e',
    '42a2b6e4781e48509faf239f6c94b5c529e97d1f20830c2d22c59f5dda058530',
    '989d996dc80f5b336b38fb1ddd251cefb9974a65dd13b37c31bed0130404de05',
    '55f442ee62f54a3d856b507e9b64c17d7df8e38b371e9b0e692a84ff4a96c993',
    'b0a30bad64df849946bd4ae585e6782d2a429e4676f7975b3df7b390e82cd328',
)
# The prior publication is a read-only subset of this extension.
PRIOR = {
    '2026-12-14': '9be127b5ef3156eb503207dd16ad5b20d7cb8354d9c930cfac31944c2243e7e5',
    '2026-12-15': '2a15d28391d0b7f60e884976dfdf95142175e721008668f3f5920f6d61d201f9',
    '2026-12-16': '8c2a79783fb9962ad7466143b3efd1ad639605214dad1d8d0458d584bfce1244',
    '2026-12-17': '8b02d7c88ecfe44fc642807cfaa7577381d8cda9a2294216bf82a3b296235f97',
    '2026-12-18': '28ccb1b1237ff8b886566cf08f87ff4e535935af744ba1b9b80e7764c0bad4a9',
    '2026-12-19': 'd7c28b7232e6a01233fe24984b0eb4ce9fcd72f00e2ff7997addde75f2dfc2d7',
    '2026-12-20': '982c3b1b5427a4db9cec263483ddc7079e05ee3dc67cee0546fb59185348ca4d',
    '2026-12-21': '513be7e087e0040ef45f82eecb520ca867a614a5f4096cf469467dcd1a629c69',
    '2026-12-22': 'f1224ad25fb2b9bd711b54f18bdf14b57c971f9d9be01ee4139e5e00dd1b876b',
    '2026-12-23': 'da7eadfebdef7e28af6dcb15faa0941cc05d72ea154501084b7e86b8b3a3e2e9',
}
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
    check_extension(days)
    return encode(dict(ORIGIN, days=days)), objects


def check_extension(days):
    expected = {(date(2026, 12, 7) + timedelta(days=i)).isoformat() for i in range(17)}
    if set(days) != expected or any(days[day]['sha256'] != h for day, h in PRIOR.items()):
        raise ValueError('Unexpected agency release window or changed prior day')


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


APPROVED = 'a323d734362fdd5a68b5060b7da03ac3aa8e0973bc83e4c248750766f3c5276e'

if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('folder', type=Path)
    parser.add_argument('--publish', action='store_true')
    args = parser.parse_args()
    index, objects = build(args.folder)
    print(digest(index), index.decode())
    if args.publish:
        publish(index, objects, Bucket('HISTORY_BACKUP'), Bucket('HISTORY_PRIMARY'))
