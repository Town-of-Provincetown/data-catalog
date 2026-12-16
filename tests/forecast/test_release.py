from datetime import datetime, timezone
import json
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory
import unittest

from scripts.pages_snapshot import digest
from scripts.release_catalog import check, main

ROOT = Path(__file__).resolve().parents[2]


def _copy_slim_browser(
    dest: Path,
    keep: tuple[str, ...] = ('forecast.wind.gfs', 'forecast.pressure.gfs'),
) -> Path:
    """Copy real browser/ with a schema-valid dataset subset for fast repeated tests."""
    src = ROOT / 'browser'
    shutil.copytree(src, dest, ignore=shutil.ignore_patterns('forecasts'))
    src_fc = src / 'data' / 'forecasts'
    dst_fc = dest / 'data' / 'forecasts'
    (dst_fc / 'latest').mkdir(parents=True, exist_ok=True)
    (dst_fc / 'runs').mkdir(parents=True, exist_ok=True)
    idx = json.loads((src_fc / 'index.json').read_text(encoding='utf-8'))
    idx['datasets'] = {k: idx['datasets'][k] for k in keep}
    (dst_fc / 'index.json').write_text(json.dumps(idx, indent=2) + '\n', encoding='utf-8')
    for dataset in keep:
        shutil.copyfile(src_fc / 'latest' / f'{dataset}.json', dst_fc / 'latest' / f'{dataset}.json')
        shutil.copytree(src_fc / 'runs' / dataset, dst_fc / 'runs' / dataset)
    return dest


class ReleaseTests(unittest.TestCase):
    def test_full_checked_in_baseline_passes_allow_expired(self):
        check(ROOT / 'browser', allow_expired=True)

    def test_old_and_corrupt(self):
        with TemporaryDirectory() as tmp:
            site = _copy_slim_browser(Path(tmp) / 'site', keep=('forecast.wind.gfs',))
            before = digest(site)
            check(site, now=datetime(2026, 12, 15, 2, tzinfo=timezone.utc))
            with self.assertRaisesRegex(ValueError, 'Expired'):
                check(site, now=datetime(2030, 1, 1, tzinfo=timezone.utc))
            with self.assertRaisesRegex(ValueError, 'Newer dataset'):
                prior = Path(tmp) / 'prior'
                shutil.copytree(site, prior)
                p = next((prior / 'data/forecasts/latest').glob('*.json'))
                info = json.loads(p.read_bytes())
                info['current_run'] = '20991231T1200Z'
                p.write_text(json.dumps(info), encoding='utf-8')
                check(site, prior, datetime(2026, 12, 15, 2, tzinfo=timezone.utc))
            self.assertEqual(before, digest(site))
            next((site / 'data/forecasts/runs').rglob('manifest.json')).write_text('{}', encoding='utf-8')
            with self.assertRaises(ValueError):
                check(site)

    def test_allow_expired_baseline_enforces_integrity_and_monotonicity(self):
        future_now = datetime(2030, 1, 1, tzinfo=timezone.utc)
        with TemporaryDirectory() as tmp:
            site = _copy_slim_browser(Path(tmp) / 'site')
            prior = Path(tmp) / 'prior'
            shutil.copytree(site, prior)

            # Expired baseline succeeds only when allow_expired=True (or --allow-expired-baseline CLI)
            check(site, prior, now=future_now, allow_expired=True)
            main(['--allow-expired-baseline', str(site), str(prior)])

            # Older current_run is STILL rejected
            prior_newer = Path(tmp) / 'prior-newer'
            shutil.copytree(prior, prior_newer)
            pointer = next((prior_newer / 'data/forecasts/latest').glob('*.json'))
            info = json.loads(pointer.read_bytes())
            info['current_run'] = '20991231T1200Z'
            pointer.write_text(json.dumps(info), encoding='utf-8')
            with self.assertRaisesRegex(ValueError, 'Newer dataset already served'):
                check(site, prior_newer, now=future_now, allow_expired=True)

            # Mutated checksums.sha256 on identical current_run is STILL rejected
            prior_mutated = Path(tmp) / 'prior-mutated'
            shutil.copytree(prior, prior_mutated)
            cs_file = next((prior_mutated / 'data/forecasts/runs').rglob('checksums.sha256'))
            cs_file.write_text(cs_file.read_text(encoding='utf-8') + '\n', encoding='utf-8')
            with self.assertRaisesRegex(ValueError, 'Mutated run'):
                check(site, prior_mutated, now=future_now, allow_expired=True)

            # Dropped dataset is STILL rejected
            site_dropped = Path(tmp) / 'site-dropped'
            shutil.copytree(site, site_dropped)
            dropped_ptr = next((site_dropped / 'data/forecasts/latest').glob('*.json'))
            dropped_name = dropped_ptr.stem
            dropped_ptr.unlink()
            idx_path = site_dropped / 'data/forecasts/index.json'
            idx = json.loads(idx_path.read_bytes())
            del idx['datasets'][dropped_name]
            idx_path.write_text(json.dumps(idx), encoding='utf-8')
            with self.assertRaisesRegex(ValueError, 'Dropped dataset'):
                check(site_dropped, prior, now=future_now, allow_expired=True)

            # Corrupt manifest is STILL rejected
            site_corrupt = Path(tmp) / 'site-corrupt'
            shutil.copytree(site, site_corrupt)
            next((site_corrupt / 'data/forecasts/runs').rglob('manifest.json')).write_text('{}', encoding='utf-8')
            with self.assertRaises(ValueError):
                check(site_corrupt, prior, now=future_now, allow_expired=True)

            # Truncated checksums.sha256 missing subsets is STILL rejected
            site_trunc = Path(tmp) / 'site-trunc'
            shutil.copytree(site, site_trunc)
            trunc_cs = next((site_trunc / 'data/forecasts/runs').rglob('checksums.sha256'))
            manifest_line = [ln for ln in trunc_cs.read_text(encoding='utf-8').splitlines() if ln.endswith('  manifest.json')][0]
            trunc_cs.write_text(manifest_line + '\n', encoding='utf-8')
            with self.assertRaisesRegex(ValueError, 'Incomplete checksum coverage'):
                check(site_trunc, prior, now=future_now, allow_expired=True)
