import hashlib
import io
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch
from zipfile import ZipFile

from forecast.snapshot import stage
from scripts.forecast_candidate import prepare, unpack
from scripts.pages_snapshot import digest
from tests.forecast.test_release import _copy_slim_browser
from tests.forecast.test_snapshot import _advance_gfs_cycle


def _zip_data_dir(data_dir: Path) -> bytes:
    buf = io.BytesIO()
    with ZipFile(buf, 'w') as archive:
        for file_path in sorted(data_dir.rglob('*')):
            if file_path.is_file():
                rel = file_path.relative_to(data_dir).as_posix()
                if rel.startswith('forecasts/') or rel == 'operational-health.json':
                    archive.write(file_path, rel)
    return buf.getvalue()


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
        for bad_name in (
            '../escape.json',
            'forecasts\\..\\escape.json',
            '/etc/passwd',
            'forecasts/../escape.json',
            'forecasts/script.sh',
        ):
            buffer = io.BytesIO()
            with ZipFile(buffer, 'w') as archive:
                archive.writestr(bad_name, '{}')
            data = buffer.getvalue()
            with TemporaryDirectory() as temp:
                with self.assertRaisesRegex(ValueError, 'Unexpected archive path'):
                    unpack(data, 'sha256:' + hashlib.sha256(data).hexdigest(), Path(temp))

    def test_unpack_and_stage_reject_previous_runs_traversal(self):
        with TemporaryDirectory() as temp:
            tmp = Path(temp)
            src = _copy_slim_browser(tmp / 'src', keep=('forecast.wind.gfs',))
            data_dir = src / 'data'
            injected = data_dir / 'forecasts' / 'injected_dir'
            injected.mkdir(parents=True)
            (injected / 'manifest.json').write_text('{}\n', encoding='utf-8')
            (injected / 'arbitrary.json').write_text('{"pwned": true}\n', encoding='utf-8')
            m_sha = hashlib.sha256((injected / 'manifest.json').read_bytes()).hexdigest()
            (injected / 'checksums.sha256').write_text(f'{m_sha}  manifest.json\n', encoding='utf-8')

            ptr_path = data_dir / 'forecasts/latest/forecast.wind.gfs.json'
            ptr = json.loads(ptr_path.read_text(encoding='utf-8'))
            ptr['previous_runs'] = [{'run_id': '../../injected_dir'}]
            ptr_path.write_text(json.dumps(ptr), encoding='utf-8')

            raw_zip = _zip_data_dir(data_dir)
            zip_digest = 'sha256:' + hashlib.sha256(raw_zip).hexdigest()
            incoming = tmp / 'raw'
            validated = tmp / 'validated'
            unpack(raw_zip, zip_digest, incoming)
            with self.assertRaisesRegex(ValueError, 'Unsafe run identifier'):
                stage(incoming, validated)
            self.assertFalse((validated / 'forecasts' / 'injected_dir').exists())

    def test_unpack_rejects_duplicate_zip_entries(self):
        import warnings

        buffer = io.BytesIO()
        with warnings.catch_warnings():
            warnings.simplefilter('ignore', UserWarning)
            with ZipFile(buffer, 'w') as archive:
                archive.writestr('forecasts/index.json', '{"a": 1}')
                archive.writestr('forecasts/index.json', '{"a": 2}')
        data = buffer.getvalue()
        with TemporaryDirectory() as temp:
            with self.assertRaisesRegex(ValueError, 'Duplicate archive entry'):
                unpack(data, 'sha256:' + hashlib.sha256(data).hexdigest(), Path(temp))

    def test_prepare_expired_candidate_and_empty_feeds_leave_browser_untouched(self):
        with TemporaryDirectory() as temp:
            tmp = Path(temp)
            browser_copy = _copy_slim_browser(tmp / 'browser', keep=('forecast.wind.gfs',))
            cand_src = _copy_slim_browser(tmp / 'cand', keep=('forecast.wind.gfs',))
            _advance_gfs_cycle(cand_src / 'data/forecasts', '20261215T0000Z')

            health_path = cand_src / 'data/operational-health.json'
            health = json.loads(health_path.read_text(encoding='utf-8'))
            health['generated_at'] = '2099-01-01T00:00:00Z'
            health['simulated_outage'] = False
            health['summary']['fresh'] = health['summary']['total_feeds']
            health['summary']['stale'] = 0
            health['summary']['warnings'] = 0
            for feed in health['feeds'].values():
                feed['status'] = 'fresh'
                feed['warning'] = False
                feed['expires_at'] = '2099-01-02T00:00:00Z'
            health_path.write_text(json.dumps(health), encoding='utf-8')

            raw_zip = _zip_data_dir(cand_src / 'data')
            pin = {'run': 11, 'sha': 'a' * 40, 'id': 22, 'digest': 'sha256:' + hashlib.sha256(raw_zip).hexdigest()}
            before = digest(browser_copy)

            with patch('scripts.forecast_candidate.identify', return_value=pin), \
                 patch('scripts.forecast_candidate.api', return_value=raw_zip):
                with self.assertRaisesRegex(ValueError, 'Expired'):
                    prepare(pin, browser_copy)
            self.assertEqual(digest(browser_copy), before)

            # total_feeds == 0 must also be rejected without mutating browser/data
            health['summary']['total_feeds'] = 0
            health['summary']['fresh'] = 0
            health['feeds'] = {}
            health_path.write_text(json.dumps(health), encoding='utf-8')
            empty_zip = _zip_data_dir(cand_src / 'data')
            empty_pin = dict(pin, digest='sha256:' + hashlib.sha256(empty_zip).hexdigest())
            with patch('scripts.forecast_candidate.identify', return_value=empty_pin), \
                 patch('scripts.forecast_candidate.api', return_value=empty_zip):
                with self.assertRaisesRegex(ValueError, 'Stale or missing feeds'):
                    prepare(empty_pin, browser_copy)
            self.assertEqual(digest(browser_copy), before)

    def test_prepare_blocks_missing_simulated_outage_forged_summary_and_smuggled_files(self):
        with TemporaryDirectory() as temp:
            tmp = Path(temp)
            browser_copy = _copy_slim_browser(tmp / 'browser', keep=('forecast.wind.gfs',))
            cand_src = _copy_slim_browser(tmp / 'cand', keep=('forecast.wind.gfs',))
            _advance_gfs_cycle(cand_src / 'data/forecasts', '20990101T0000Z', shift_hours=24 * 365 * 73)

            health_path = cand_src / 'data/operational-health.json'
            base_health = json.loads(health_path.read_text(encoding='utf-8'))
            base_health['generated_at'] = '2099-01-01T00:00:00Z'
            base_health['simulated_outage'] = False
            base_health['summary']['fresh'] = base_health['summary']['total_feeds']
            base_health['summary']['stale'] = 0
            base_health['summary']['warnings'] = 0
            for feed in base_health['feeds'].values():
                feed['status'] = 'fresh'
                feed['warning'] = False
                feed['expires_at'] = '2099-01-02T00:00:00Z'
            before = digest(browser_copy)

            # 1. R2-F3: missing simulated_outage must fail closed and leave browser/data byte-identical
            no_flag = json.loads(json.dumps(base_health))
            no_flag.pop('simulated_outage', None)
            health_path.write_text(json.dumps(no_flag), encoding='utf-8')
            raw_zip = _zip_data_dir(cand_src / 'data')
            pin = {'run': 12, 'sha': 'a' * 40, 'id': 23, 'digest': 'sha256:' + hashlib.sha256(raw_zip).hexdigest()}
            with patch('scripts.forecast_candidate.identify', return_value=pin), \
                 patch('scripts.forecast_candidate.api', return_value=raw_zip):
                with self.assertRaisesRegex(ValueError, 'outage'):
                    prepare(pin, browser_copy)
            self.assertEqual(digest(browser_copy), before)

            # 2. R2-F3: forged summary.fresh == total_feeds with stale feed must fail closed
            forged_stale = json.loads(json.dumps(base_health))
            forged_stale['feeds']['water.observed']['status'] = 'stale'
            health_path.write_text(json.dumps(forged_stale), encoding='utf-8')
            stale_zip = _zip_data_dir(cand_src / 'data')
            stale_pin = dict(pin, digest='sha256:' + hashlib.sha256(stale_zip).hexdigest())
            with patch('scripts.forecast_candidate.identify', return_value=stale_pin), \
                 patch('scripts.forecast_candidate.api', return_value=stale_zip):
                with self.assertRaisesRegex(ValueError, 'Stale or expired feed'):
                    prepare(stale_pin, browser_copy)
            self.assertEqual(digest(browser_copy), before)

            # 3. R2-F3: forged summary.fresh == total_feeds with expired feed must fail closed
            forged_exp = json.loads(json.dumps(base_health))
            forged_exp['feeds']['water.observed']['expires_at'] = '2020-01-01T00:00:00Z'
            health_path.write_text(json.dumps(forged_exp), encoding='utf-8')
            exp_zip = _zip_data_dir(cand_src / 'data')
            exp_pin = dict(pin, digest='sha256:' + hashlib.sha256(exp_zip).hexdigest())
            with patch('scripts.forecast_candidate.identify', return_value=exp_pin), \
                 patch('scripts.forecast_candidate.api', return_value=exp_zip):
                with self.assertRaisesRegex(ValueError, 'Stale or expired feed'):
                    prepare(exp_pin, browser_copy)
            self.assertEqual(digest(browser_copy), before)

            # 4. R2-F1: valid candidate zip with extra unchecksummed files must NOT smuggle them into browser/data/forecasts
            health_path.write_text(json.dumps(base_health), encoding='utf-8')
            (cand_src / 'data/forecasts/latest/subdir').mkdir(parents=True, exist_ok=True)
            (cand_src / 'data/forecasts/latest/subdir/injected.json').write_text('{"injected": true}\n', encoding='utf-8')
            (cand_src / 'data/forecasts/runs/forecast.wind.gfs/20990101T0000Z/unchecksummed.json').write_text(
                '{"smuggled": true}\n', encoding='utf-8'
            )
            smuggle_zip = _zip_data_dir(cand_src / 'data')
            smuggle_pin = dict(pin, digest='sha256:' + hashlib.sha256(smuggle_zip).hexdigest())
            with patch('scripts.forecast_candidate.identify', return_value=smuggle_pin), \
                 patch('scripts.forecast_candidate.api', return_value=smuggle_zip):
                prepare(smuggle_pin, browser_copy)

            fc_out = browser_copy / 'data/forecasts'
            self.assertEqual(
                json.loads((fc_out / 'latest/forecast.wind.gfs.json').read_text(encoding='utf-8'))['current_run'],
                '20990101T0000Z',
            )
            self.assertFalse((fc_out / 'latest/subdir/injected.json').exists())
            self.assertFalse((fc_out / 'latest/subdir').exists())
            self.assertFalse((fc_out / 'runs/forecast.wind.gfs/20990101T0000Z/unchecksummed.json').exists())

    def test_identify_requires_successful_production_refresh(self):
        from scripts.forecast_candidate import identify

        base_run = {
            'id': 501,
            'run_attempt': 2,
            'path': '.github/workflows/forecast-refresh.yml',
            'head_branch': 'production',
            'event': 'workflow_dispatch',
            'head_repository': {'full_name': 'Town-of-Provincetown/data-catalog'},
            'conclusion': 'success',
            'head_sha': 'b' * 40,
        }
        artifacts = {
            'artifacts': [
                {'id': 9001, 'name': 'candidate-501-2', 'expired': False, 'digest': 'sha256:' + 'c' * 64},
            ]
        }

        def fake_api(path):
            if path == 'runs/501':
                return json.dumps(base_run).encode('utf-8')
            if path == 'runs/501/artifacts':
                return json.dumps(artifacts).encode('utf-8')
            raise AssertionError(f'Unexpected path {path}')

        with patch('scripts.forecast_candidate.api', side_effect=fake_api):
            self.assertEqual(
                identify(501),
                {'run': 501, 'sha': 'b' * 40, 'id': 9001, 'digest': 'sha256:' + 'c' * 64},
            )

        for bad_override in (
            {'head_branch': 'staging'},
            {'head_branch': 'development'},
            {'path': '.github/workflows/catalog-health.yml'},
            {'event': 'pull_request'},
            {'head_repository': {'full_name': 'fork-owner/data-catalog'}},
            {'conclusion': 'failure'},
        ):
            bad_run = dict(base_run, **bad_override)
            with patch('scripts.forecast_candidate.api', return_value=json.dumps(bad_run).encode('utf-8')):
                with self.assertRaisesRegex(ValueError, 'production refresh'):
                    identify(501)

    def test_changed_run_cannot_replace_reviewed_bytes(self):
        with patch('scripts.forecast_candidate.identify', return_value={'run': 7, 'id': 2}):
            with self.assertRaisesRegex(ValueError, 'replaced'):
                prepare({'run': 7, 'id': 1}, Path('browser'))
