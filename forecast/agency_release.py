"""Publish only reviewed agency evidence, outside the as-issued edition namespace."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
import json
from pathlib import Path
import re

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
    '2026-12-07': '14d8b170f9a597f769c9eb017d7b2a3fd90997f451942ac4d0da25a72cc73a09',
    '2026-12-08': '0a86799cc9b57e731d134ed8096b72b028ea57f340a4ce2af7d7e8beec5a75b5',
    '2026-12-09': '818b1b262eea3fd3f87f46e529025486023d955726e8405eb6c346e22b2b1505',
    '2026-12-10': '92415b7c08162f98a0a4ffc5c1a2260f563db1cdc7bcaa9261412fb30a5e5dd1',
    '2026-12-11': '16f6b53ae36f33048361024b91c89f589c0b0707bac7d9513fc184c9e1747612',
    '2026-12-12': '7a22c1f8932a085b8f2f4a417501ee0f13e87fb16536ada5690030aaa5fb59df',
    '2026-12-13': 'b273a933980911e622beb36b734cc8e2d0d0ebc32b2bfd518cb82be618d513e3',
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
MONTHS = '73b61afedd6bdc20dec4892363cee635fe27c8de32879b27db913b009d8de24a'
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
    manifest = (folder / 'months.json').read_bytes()
    if digest(manifest) != MONTHS:
        raise ValueError('Unreviewed monthly inputs')
    for sha in (*json.loads(manifest), *SOURCES):
        if not re.fullmatch('[0-9a-f]{64}', sha):
            raise ValueError('Invalid input digest')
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
    start, end = date(2025, 3, 1), date(2026, 12, 24)
    expected = {(start + timedelta(days=i)).isoformat() for i in range((end-start).days)}
    if set(days) != expected or any(days[day]['sha256'] != h for day, h in PRIOR.items()):
        raise ValueError('Unexpected agency release window or changed prior day')


def publish(index, objects, backup, primary):
    if digest(index) != APPROVED or backup.name == primary.name:
        raise ValueError('Unapproved index or recovery configuration')
    rows = list(json.loads(index)['days'].values())
    for row in rows:
        body = objects[row['sha256']]
        if digest(body) != row['sha256'] or len(body) != row['bytes']:
            raise ValueError('Corrupt day')

    def write(row):
        sha = row['sha256']
        store.put('v1/objects/' + sha, objects[sha])

    # Drain every create-only write and readback before publishing each index.
    with ThreadPoolExecutor(max_workers=6) as pool:
        for store in (backup, primary):
            for _ in pool.map(write, rows):
                pass
            store.put('v1/objects/' + APPROVED, index)


APPROVED = '33b15b104330fc55150c8b33ea225f5c2db70b6a971f6f991afc103ba7f9dbbf'

if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('folder', type=Path)
    parser.add_argument('--publish', action='store_true')
    args = parser.parse_args()
    index, objects = build(args.folder)
    print(digest(index), index.decode())
    if args.publish:
        publish(index, objects, Bucket('HISTORY_BACKUP'), Bucket('HISTORY_PRIMARY'))
