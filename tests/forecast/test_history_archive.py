import io
import json
from pathlib import Path
import tarfile
import tempfile
import unittest
from unittest.mock import patch

from forecast.history_archive import archive, extract, digest


class Memory:
    def __init__(self, name):
        self.name = name
        self.data = {}

    def read(self, key):
        return self.data.get(key)

    def put(self, key, value):
        if self.data.setdefault(key, value) != value:
            raise ValueError('immutable')


class HistoryTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        (self.root/'grid').write_bytes(b'grid')
        self.primary, self.backup = Memory('primary'), Memory('backup')
        self.proof = dict(run=1, attempt=1, published_at='2026-12-24T01:04:01Z')
        check = patch('forecast.history_archive.collect', return_value=(
            dict(generated_at='2026-12-24T01:00:00Z', edition='2026-12-24.1'), ['grid']))
        check.start()
        self.addCleanup(check.stop)

    def save(self, stations=None):
        return archive(self.root, self.proof, self.primary, self.backup, stations)

    def test_rollover_and_restore(self):
        row = self.save({'observation':1})
        key = 'v1/editions/'+row['sha256']+'.json'
        self.assertEqual(digest(self.primary.data[key]),row['sha256'])
        self.assertEqual(self.save({'observation':2}),row)
        self.primary.data.clear()
        self.assertEqual(self.save(),row)
        self.assertEqual(self.primary.data,self.backup.data)
        self.proof.update(run=2,published_at='2026-12-24T02:04:01Z')
        self.assertNotEqual(self.save(),row)
        self.assertEqual(len([k for k in self.primary.data if '/days/' in k]),2)
        self.assertEqual(digest(self.primary.data[key]),row['sha256'])

    def test_damaged_backup_stops_publication(self):
        self.backup.data['v1/objects/'+digest(b'grid')] = b'wrong'
        with self.assertRaises(ValueError):
            self.save()
        self.assertFalse(self.primary.data)

    def test_deny_unsafe_archive_paths(self):
        buf = io.BytesIO()
        with tarfile.open(fileobj=buf,mode='w') as tar:
            tar.addfile(tarfile.TarInfo('./data/forecasts/../file'))
        buf.seek(0)
        with self.assertRaises(ValueError):
            extract(buf,self.root)
