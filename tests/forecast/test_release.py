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

    def test_rejects_symlinked_pointers_non_forecast_kinds_and_subset_hash_mismatch(self):
        import hashlib

        with TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            # 1. R2-F5: symlinked latest/*.json pointer pointing outside forecasts_root is rejected
            site_ptr = _copy_slim_browser(tmp_path / 'site-sym-ptr', keep=('forecast.wind.gfs',))
            ptr = site_ptr / 'data/forecasts/latest/forecast.wind.gfs.json'
            outside_ptr = tmp_path / 'outside_ptr.json'
            outside_ptr.write_bytes(ptr.read_bytes())
            ptr.unlink()
            ptr.symlink_to(outside_ptr)
            with self.assertRaisesRegex(ValueError, 'Unsafe path'):
                check(site_ptr, allow_expired=True)

            # 2. R2-F5: symlinked index.json pointing outside forecasts_root is rejected
            site_idx = _copy_slim_browser(tmp_path / 'site-sym-idx', keep=('forecast.wind.gfs',))
            idx_file = site_idx / 'data/forecasts/index.json'
            outside_idx = tmp_path / 'outside_idx.json'
            outside_idx.write_bytes(idx_file.read_bytes())
            idx_file.unlink()
            idx_file.symlink_to(outside_idx)
            with self.assertRaisesRegex(ValueError, 'Unsafe path'):
                check(site_idx, allow_expired=True)

            # 3. R2-F4: synthetic=False + data_kind='observation'/'astronomical' rejected
            for bad_kind in ('observation', 'astronomical'):
                site_kind = _copy_slim_browser(tmp_path / f'site-{bad_kind}', keep=('forecast.wind.gfs',))
                fc = site_kind / 'data/forecasts'
                idx = json.loads((fc / 'index.json').read_text(encoding='utf-8'))
                idx['datasets']['forecast.wind.gfs']['data_kind'] = bad_kind
                idx['datasets']['forecast.wind.gfs']['synthetic'] = False
                (fc / 'index.json').write_text(json.dumps(idx), encoding='utf-8')

                r_dir = next((fc / 'runs/forecast.wind.gfs').iterdir())
                m_path = r_dir / 'manifest.json'
                man = json.loads(m_path.read_text(encoding='utf-8'))
                man['data_kind'] = bad_kind
                man['synthetic'] = False
                lines = []
                for info in man['subsets'].values():
                    sub_p = r_dir / info['path']
                    sub = json.loads(sub_p.read_text(encoding='utf-8'))
                    sub['data_kind'] = bad_kind
                    sub['synthetic'] = False
                    raw_sub = (json.dumps(sub, separators=(',', ':')) + '\n').encode('utf-8')
                    sub_p.write_bytes(raw_sub)
                    sha = hashlib.sha256(raw_sub).hexdigest()
                    info['sha256'] = sha
                    info['bytes'] = len(raw_sub)
                    lines.append(f'{sha}  {info["path"]}')
                raw_man = (json.dumps(man, indent=2) + '\n').encode('utf-8')
                m_path.write_bytes(raw_man)
                lines.append(f'{hashlib.sha256(raw_man).hexdigest()}  manifest.json')
                (r_dir / 'checksums.sha256').write_text('\n'.join(sorted(lines)) + '\n', encoding='utf-8')
                with self.assertRaisesRegex(ValueError, 'Non-forecast'):
                    check(site_kind, allow_expired=True)

            # 4. Subset metadata sha256 mismatch inside manifest.json is rejected
            site_hash = _copy_slim_browser(tmp_path / 'site-hash', keep=('forecast.wind.gfs',))
            h_dir = next((site_hash / 'data/forecasts/runs/forecast.wind.gfs').iterdir())
            hm_path = h_dir / 'manifest.json'
            hman = json.loads(hm_path.read_text(encoding='utf-8'))
            hman['subsets']['harbor']['sha256'] = '0' * 64
            raw_hman = (json.dumps(hman, indent=2) + '\n').encode('utf-8')
            hm_path.write_bytes(raw_hman)
            hlines = []
            for ln in (h_dir / 'checksums.sha256').read_text(encoding='utf-8').splitlines():
                if ln.endswith('  manifest.json'):
                    hlines.append(f'{hashlib.sha256(raw_hman).hexdigest()}  manifest.json')
                elif ln.strip():
                    hlines.append(ln)
            (h_dir / 'checksums.sha256').write_text('\n'.join(sorted(hlines)) + '\n', encoding='utf-8')
            with self.assertRaisesRegex(ValueError, 'sha256 mismatch'):
                check(site_hash, allow_expired=True)

    def test_rejects_symlinked_data_and_forecasts_directories(self):
        with TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            valid_site = _copy_slim_browser(tmp_path / 'valid-site', keep=('forecast.wind.gfs',))

            # 1. Symlinked root/data pointing outside root
            site_sym_data = _copy_slim_browser(tmp_path / 'site-sym-data', keep=('forecast.wind.gfs',))
            outside_data = tmp_path / 'outside-data'
            shutil.move(str(site_sym_data / 'data'), str(outside_data))
            (site_sym_data / 'data').symlink_to(outside_data)
            with self.assertRaises(ValueError):
                check(site_sym_data, allow_expired=True)

            # 2. Symlinked root/data/forecasts pointing outside root
            site_sym_fc = _copy_slim_browser(tmp_path / 'site-sym-fc', keep=('forecast.wind.gfs',))
            outside_fc = tmp_path / 'outside-fc'
            shutil.move(str(site_sym_fc / 'data/forecasts'), str(outside_fc))
            (site_sym_fc / 'data/forecasts').symlink_to(outside_fc)
            with self.assertRaises(ValueError):
                check(site_sym_fc, allow_expired=True)

            # 3. Symlinked root/data/forecasts pointing inside root (internal symlink also refused)
            site_int_fc = _copy_slim_browser(tmp_path / 'site-int-fc', keep=('forecast.wind.gfs',))
            internal_fc = site_int_fc / 'alt_forecasts'
            shutil.move(str(site_int_fc / 'data/forecasts'), str(internal_fc))
            (site_int_fc / 'data/forecasts').symlink_to(internal_fc)
            with self.assertRaisesRegex(ValueError, 'Symlink refused'):
                check(site_int_fc, allow_expired=True)

            # 4. Symlinked prior/data/forecasts pointing outside prior
            prior_sym_fc = _copy_slim_browser(tmp_path / 'prior-sym-fc', keep=('forecast.wind.gfs',))
            outside_prior_fc = tmp_path / 'outside-prior-fc'
            shutil.move(str(prior_sym_fc / 'data/forecasts'), str(outside_prior_fc))
            (prior_sym_fc / 'data/forecasts').symlink_to(outside_prior_fc)
            with self.assertRaises(ValueError):
                check(valid_site, prior_sym_fc, allow_expired=True)

            # 5. Symlinked prior/data pointing outside prior
            prior_sym_data = _copy_slim_browser(tmp_path / 'prior-sym-data', keep=('forecast.wind.gfs',))
            outside_prior_data = tmp_path / 'outside-prior-data'
            shutil.move(str(prior_sym_data / 'data'), str(outside_prior_data))
            (prior_sym_data / 'data').symlink_to(outside_prior_data)
            with self.assertRaises(ValueError):
                check(valid_site, prior_sym_data, allow_expired=True)
