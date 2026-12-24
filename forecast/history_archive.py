"""Append-only history from verified Catalog Pages production releases."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from hashlib import sha256
import io
import json
import os
from pathlib import Path
import re
import subprocess
import tarfile
import tempfile
import zipfile

from .history_models import collect
from .timegrid import parse_utc

REPO = 'Town-of-Provincetown/data-catalog'
MAX = 16 * 1024**2


def encode(value):
    return json.dumps(value, allow_nan=False, sort_keys=True, separators=(',', ':')).encode()


def digest(body):
    return sha256(body).hexdigest()


def release(run, root):
    """Only the selected artifact from the successful publish attempt is eligible."""
    if not re.fullmatch('[0-9]{1,14}', run):
        raise ValueError('Invalid run')

    def get(path, raw=False):
        data = subprocess.check_output(['gh', 'api', f'repos/{REPO}/actions/{path}'],
                                       env={k:v for k,v in os.environ.items() if not k.startswith('HISTORY_')})
        return data if raw else json.loads(data)

    prefix = 'runs/' + run
    info = get(prefix)
    if (info['path'] != '.github/workflows/catalog-pages.yml' or
            info['head_repository']['full_name'] != REPO or info['head_branch'] != 'production'
            or info['event'] not in ('push', 'workflow_dispatch') or info['conclusion'] != 'success'):
        raise ValueError('Not a successful production Pages run')
    attempt = info['run_attempt']
    jobs = get(f'{prefix}/attempts/{attempt}/jobs')['jobs']
    published = [j for j in jobs if j['name'] == 'publish' and j['conclusion'] == 'success']
    if not published and all(j['conclusion'] == 'skipped' for j in jobs if j['name'] == 'publish'):
        return None
    job, = published
    if not any(s['name'] == 'Verify live production publication' and s['conclusion'] == 'success'
               for s in job['steps']):
        raise ValueError('Missing public verification')
    art, = [a for a in get(prefix + '/artifacts')['artifacts'] if a['name'] == f'selected-{attempt}']
    if art['expired'] or art['size_in_bytes'] > 128 * 1024**2:
        raise ValueError('Missing or oversized release')
    data = get(f"artifacts/{art['id']}/zip", True)
    if 'sha256:' + digest(data) != art['digest']:
        raise ValueError('Release artifact digest mismatch')
    with zipfile.ZipFile(io.BytesIO(data)) as bundle:
        if bundle.getinfo('artifact.tar').file_size > 512 * 1024**2:
            raise ValueError('Oversized artifact')
        with bundle.open('artifact.tar') as stream:
            extract(stream, root)
    return dict(run=int(run), attempt=attempt, revision=info['head_sha'],
                artifact_sha256=digest(data), published_at=job['completed_at'])


def extract(stream, root):
    total = 0
    with tarfile.open(fileobj=stream, mode='r|') as archive:
        for item in archive:
            path = item.name.removeprefix('./')
            if not path.startswith('data/forecasts/') or item.isdir():
                continue
            relative = path[len('data/forecasts/'):]
            total += item.size
            if (not item.isfile() or not relative or '..' in relative.split('/')
                    or relative.startswith('/') or item.size > MAX or total > 128 * 1024**2):
                raise ValueError('Invalid archive entry')
            target = root / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            with target.open('xb') as out:
                out.write(archive.extractfile(item).read())


class Bucket:
    def __init__(self, name):
        import boto3
        from botocore.config import Config
        cfg = json.loads(os.environ[name])
        self.name = cfg['bucketName']
        self.client = boto3.client('s3', endpoint_url=cfg['endpoint'], region_name=cfg['region'],
            aws_access_key_id=cfg['accessKeyId'], aws_secret_access_key=cfg['secretAccessKey'],
            config=Config(s3={'addressing_style':'virtual'}, retries={'max_attempts':4},
                          connect_timeout=8, read_timeout=20))

    def read(self, key):
        try:
            reply = self.client.get_object(Bucket=self.name, Key=key)
        except self.client.exceptions.NoSuchKey:
            return None
        with reply['Body'] as source:
            body = source.read(MAX+1)
        if len(body) > MAX:
            raise ValueError('Oversized object')
        return body

    def put(self, key, body):
        previous = self.read(key)
        if previous is None:
            self.client.put_object(Bucket=self.name, Key=key, Body=body, IfNoneMatch='*')
            previous = self.read(key)
        if previous != body:
            raise ValueError('Conflicting or damaged archive object')


def archive(root, evidence, primary, backup, stations=None):
    metadata, paths = collect(root)
    when = evidence['published_at']
    if primary.name == backup.name or parse_utc(when) < parse_utc(metadata['generated_at']):
        raise ValueError('Invalid release time or recovery target')
    prefix = 'v1/days/' + when[:10] + '/' + when[11:19].replace(':','') + '-'
    record = f"v1/receipts/{evidence['run']}-{evidence['attempt']}.json"
    previous = backup.read(record)
    if previous:
        manifest = json.loads(previous)
        if manifest['release'] != evidence:
            raise ValueError('Conflicting release evidence')
        if 'stations.json' in manifest['files']:
            stations = json.loads(backup.read('v1/objects/' + manifest['files']['stations.json']['sha256']))
        else:
            stations = None
    blobs = {path:(root / path).read_bytes() for path in paths}
    if stations is not None:
        blobs['stations.json'] = encode(stations)
    files = {path:{'sha256':digest(data),'bytes':len(data)} for path,data in blobs.items()}
    if any(len(data)>MAX for data in blobs.values()):
        raise ValueError('Oversized historical dataset')
    edition = encode(dict(metadata, version=1, captured_at=when, release=evidence, files=files))
    if previous and previous != edition:
        raise ValueError('Issued record changed')
    summary = dict(sha256=digest(edition), captured_at=when,
                   generated_at=metadata['generated_at'], edition=metadata['edition'])
    objects = {'v1/objects/'+digest(data):data for data in blobs.values()}
    for bucket in (backup, primary):
        with ThreadPoolExecutor(8) as pool:
            list(pool.map(bucket.put, objects.keys(), objects.values()))
        bucket.put('v1/editions/'+digest(edition)+'.json', edition)
        bucket.put(record, edition)
        bucket.put(prefix+digest(edition)+'.json', encode(summary))
    return summary


def main():
    with tempfile.TemporaryDirectory() as work:
        root = Path(work)
        evidence = release(os.environ['PAGES_RUN'], root)
        if evidence is None:
            print('No production publication')
            return
        stations = None
        age = (datetime.now(timezone.utc) - parse_utc(evidence['published_at'])).total_seconds()
        if 0 <= age <= 1800:
            from .history_stations import capture
            stations = capture()
        print(encode(archive(root, evidence, Bucket('HISTORY_PRIMARY'),
                             Bucket('HISTORY_BACKUP'), stations)).decode())


if __name__ == '__main__':
    main()
