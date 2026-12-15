"""Capture a complete verified Pages root, including operational forecast history."""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.request import urlopen
from urllib.parse import quote
import hashlib, json, sys, subprocess, re
from urllib.error import HTTPError
from forecast.validator import validate_catalog_index, validate_health_report

URL='https://town-of-provincetown.github.io/data-catalog/'

def fetch(name):
    with urlopen(URL+quote(name)+'?verify=release', timeout=30) as r:
        return r.read()

def files(root):
    return sorted(p.relative_to(root).as_posix() for p in root.rglob('*') if p.is_file())

def snapshot(root):
    index='data/forecasts/index.json'
    before=fetch(index)
    try:
        revision=fetch('revision.txt')
    except HTTPError as exc:
        if exc.code!=404:
            raise
    else:
        if not re.fullmatch(rb'[a-f0-9]{40}\n?',revision):
            raise ValueError('Unknown production revision')
        root.mkdir(parents=True,exist_ok=True)
        (root/'revision.txt').write_bytes(revision)
    names=set(subprocess.check_output(['git','ls-tree','-r','--name-only','HEAD','browser'],text=True).splitlines())
    names={n[len('browser/'):] for n in names if not n.startswith('browser/data/forecasts/')}
    def save(n):
        if '..' in n or n.startswith('/'):
            raise ValueError('Unsafe artifact path')
        dest=root/n
        dest.parent.mkdir(exist_ok=True,parents=True)
        dest.write_bytes(fetch(n))
    info=json.loads(before)
    validate_catalog_index(info)
    for dataset,item in info['datasets'].items():
        if not re.fullmatch(r'[a-z0-9.-]+',dataset):
            raise ValueError(dataset)
        pointer=f'data/forecasts/latest/{dataset}.json'
        save(pointer)
        data=json.loads((root/pointer).read_bytes())
        if item['current_run']!=data['current_run']:
            raise ValueError(dataset)
        for run in [data['current_run']]+[x['run_id'] for x in data['previous_runs']]:
            if not run.isalnum():
                raise ValueError(run)
            prefix=f'data/forecasts/runs/{dataset}/{run}/'
            save(prefix+'checksums.sha256')
            for line in (root/prefix/'checksums.sha256').read_text().splitlines():
                names.add(prefix+line.split()[1])
    with ThreadPoolExecutor(6) as pool:
        list(pool.map(save,sorted(names)))
    validate_health_report(json.loads((root/'data/operational-health.json').read_bytes()))
    if before!=fetch(index):
        raise ValueError('Concurrent refresh')
    (root/index).write_bytes(before)
    from forecast.snapshot import verify as verify_forecasts
    verify_forecasts(root/'data/forecasts')

def digest(root):
    return hashlib.sha256(json.dumps({n:hashlib.sha256((root/n).read_bytes()).hexdigest() for n in files(root)},sort_keys=True).encode()).hexdigest()

def verify(root):
    def compare(n):
        if fetch(n)!=(root/n).read_bytes():
            raise ValueError('Publication differs: '+n)
    with ThreadPoolExecutor(6) as pool:
        list(pool.map(compare,files(root)))

if __name__=='__main__':
    action,path=sys.argv[1:]
    root=Path(path)
    if action=='capture':
        snapshot(root)
    elif action=='verify':
        verify(root)
    elif action!='digest':
        raise ValueError(action)
    print(digest(root))
