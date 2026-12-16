import hashlib
import io
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch
from zipfile import ZipFile

from scripts.forecast_candidate import prepare, unpack


class CandidateTests(TestCase):
    def test_digest_and_dataset_scope(self):
        buffer = io.BytesIO()
        with ZipFile(buffer, 'w') as archive:
            archive.writestr('forecasts/index.json', '{}')
            archive.writestr('operational-health.json', '{}')
            archive.writestr('index.html', 'unexpected')
        data = buffer.getvalue()
        with TemporaryDirectory() as temp:
            out = Path(temp)
            with self.assertRaises(ValueError):
                unpack(data, 'sha256:bad', out)
            unpack(data, 'sha256:' + hashlib.sha256(data).hexdigest(), out)
            self.assertFalse((out / 'index.html').exists())
            self.assertEqual((out / 'forecasts/index.json').read_bytes(), b'{}')

    def test_unpack_rejects_traversal_and_unexpected_extensions(self):
        for bad_name in ('forecasts/../escape.json', 'forecasts/script.sh'):
            buffer = io.BytesIO()
            with ZipFile(buffer, 'w') as archive:
                archive.writestr(bad_name, '{}')
            data = buffer.getvalue()
            with TemporaryDirectory() as temp:
                with self.assertRaisesRegex(ValueError, 'Unexpected archive path'):
                    unpack(data, 'sha256:' + hashlib.sha256(data).hexdigest(), Path(temp))

    def test_changed_run_cannot_replace_reviewed_bytes(self):
        with patch('scripts.forecast_candidate.identify', return_value={'run': 7, 'id': 2}):
            with self.assertRaisesRegex(ValueError, 'replaced'):
                prepare({'run': 7, 'id': 1}, Path('browser'))
