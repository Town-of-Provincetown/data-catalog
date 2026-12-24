"""Offline checks against the Town's recorded 15 December source window."""
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory
import unittest

from forecast.history_models import collect, _rights
from forecast.spatial.rolling import encode, parse_utc, read, stage

ROOT = Path(__file__).resolve().parents[2]


class ModelArchiveTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        temp = TemporaryDirectory()
        cls.addClassCleanup(temp.cleanup)
        site = Path(temp.name)
        cls.root = site / 'browser/data/forecasts'
        shutil.copytree(ROOT / 'browser/data/forecasts', cls.root)
        cls.digest = stage(site, cls.root / 'spatial', now=parse_utc('2026-12-15T02:00:00Z'))
        cls.folder = cls.root / 'spatial/editions' / cls.digest

    def replace(self, path, data):
        self.addCleanup(path.write_bytes, path.read_bytes())
        path.write_bytes(data)

    def test_only_selected_objects_survive_restore(self):
        metadata, files = collect(self.root)
        self.assertEqual(metadata['spatial_sha256'], self.digest)
        self.assertEqual(len(metadata['datasets']), 11)
        self.assertEqual(len(set(files)), 83)
        self.assertEqual(len(metadata['assets']), 3)
        self.assertIn('CC BY 4.0', ' '.join(metadata['attribution']))
        with TemporaryDirectory() as dest:
            for name in files:
                target = Path(dest) / name
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(self.root / name, target)
            self.assertEqual(collect(Path(dest)), (metadata, files))

    def test_corruption(self):
        pack = self.folder / 'weather-waves.json'
        self.replace(pack, pack.read_bytes() + b' ')
        with self.assertRaises(ValueError):
            collect(self.root)

    def test_source_must_match_publication(self):
        path = self.root / 'index.json'
        self.replace(path, path.read_bytes() + b' ')
        with self.assertRaisesRegex(ValueError, 'indexes disagree'):
            collect(self.root)

    def test_corrupt_subset(self):
        manifest = read(self.root / 'index.json')['datasets']['forecast.pressure.gfs']['manifest_path']
        path = (self.root / manifest).parent / 'pressure/harbor.json'
        self.replace(path, b'{}')
        with self.assertRaisesRegex(ValueError, 'SHA-256 mismatch'):
            collect(self.root)

    def test_unsafe_edition(self):
        self.replace(self.root / 'spatial/latest.json', encode({'schema_version': 1, 'sha256': '../out'}))
        with self.assertRaisesRegex(ValueError, 'pointer'):
            collect(self.root)

    def test_changed_license_requires_review(self):
        for item in read(self.root / 'index.json')['datasets'].values():
            manifest = read(self.root / item['manifest_path'])
            for field in ('provider', 'redistribution', 'license', 'attribution'):
                with self.assertRaisesRegex(ValueError, 'rights'):
                    _rights(manifest['model_id'], {**manifest, field: ''})
