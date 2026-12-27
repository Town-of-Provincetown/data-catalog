from datetime import datetime, timedelta, timezone
from functools import partial
import hashlib
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from threading import Thread
import unittest
from unittest.mock import patch
from urllib.error import HTTPError

from forecast.publisher import publish_run
from forecast.snapshot import restore, stage, verify
from scripts import pages_snapshot
from tests.forecast.test_release import _copy_slim_browser

ROOT = Path(__file__).resolve().parents[2]


class _QuietHandler(SimpleHTTPRequestHandler):
    def log_message(self, format, *args):
        return


class _SwitchableRootHandler(_QuietHandler):
    root_dir = ""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=self.root_dir, **kwargs)


def _advance_gfs_cycle(forecasts_root: Path, new_run_id: str, shift_hours: int = 6) -> None:
    dataset = "forecast.wind.gfs"
    pointer = json.loads((forecasts_root / "latest" / f"{dataset}.json").read_text(encoding="utf-8"))
    old_dir = forecasts_root / "runs" / dataset / pointer["current_run"]
    manifest = json.loads((old_dir / "manifest.json").read_text(encoding="utf-8"))

    def shift_iso(value: str) -> str:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00")) + timedelta(hours=shift_hours)
        return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    manifest["run_id"] = new_run_id
    manifest["run_time"] = shift_iso(manifest["run_time"])
    manifest["issued_at"] = shift_iso(manifest["issued_at"])
    manifest["retrieved_at"] = shift_iso(manifest["retrieved_at"])
    manifest["expires_at"] = shift_iso(manifest["expires_at"])
    manifest["valid_times"] = [shift_iso(t) for t in manifest["valid_times"]]
    manifest["valid_from"] = manifest["valid_times"][0]
    manifest["valid_to"] = manifest["valid_times"][-1]

    subsets = {}
    for region, info in manifest["subsets"].items():
        subset = json.loads((old_dir / info["path"]).read_text(encoding="utf-8"))
        subset["run_id"] = new_run_id
        subset["run_time"] = manifest["run_time"]
        subset["issued_at"] = manifest["issued_at"]
        subset["expires_at"] = manifest["expires_at"]
        subset["valid_times"] = manifest["valid_times"]
        if "valid_from" in subset:
            subset["valid_from"] = manifest["valid_from"]
        if "valid_to" in subset:
            subset["valid_to"] = manifest["valid_to"]
        subsets[region] = subset

    publish_run(forecasts_root, manifest, subsets)


def _init_git_repo_with_remote(workdir: Path, remote: Path) -> str:
    subprocess.run(["git", "init", "--bare", "-b", "production", str(remote)], check=True, stdout=subprocess.DEVNULL)
    subprocess.run(["git", "init", "-b", "production"], cwd=workdir, check=True, stdout=subprocess.DEVNULL)
    subprocess.run(["git", "config", "user.email", "test@example.invalid"], cwd=workdir, check=True)
    subprocess.run(["git", "config", "user.name", "Test Runner"], cwd=workdir, check=True)
    (workdir / "marker.txt").write_text("test-production-commit\n", encoding="utf-8")
    subprocess.run(["git", "add", "marker.txt"], cwd=workdir, check=True)
    subprocess.run(["git", "commit", "-m", "test production commit"], cwd=workdir, check=True, stdout=subprocess.DEVNULL)
    sha = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=workdir, text=True).strip()
    subprocess.run(["git", "remote", "add", "origin", str(remote)], cwd=workdir, check=True)
    subprocess.run(["git", "push", "origin", "HEAD:refs/heads/production"], cwd=workdir, check=True, stderr=subprocess.DEVNULL)
    return sha


class ForecastSnapshotTests(unittest.TestCase):
    def test_snapshot_read_retries_only_temporary_gateway_errors(self):
        from io import BytesIO

        def failure(code):
            return HTTPError('https://example.org/index.json', code, 'unavailable', {}, None)

        with patch.object(pages_snapshot.time, 'sleep') as sleep, patch.object(pages_snapshot, 'urlopen') as get:
            get.side_effect = [failure(503), failure(502), failure(504), BytesIO(b'complete')]
            self.assertEqual(pages_snapshot.fetch('index.json'), b'complete')
            self.assertEqual(sleep.call_count, 3)
            self.assertEqual(len({call.args[0] for call in get.call_args_list}), 4)
            for code, expected in [(503, 4), (404, 1), (403, 1)]:
                get.reset_mock()
                get.side_effect = [failure(code) for _ in range(expected)]
                with self.assertRaises(HTTPError) as caught:
                    pages_snapshot.fetch('index.json')
                self.assertEqual(caught.exception.code, code)
                caught.exception.close()
                self.assertEqual(get.call_count, expected)

    def test_restore_and_reject_corruption(self):
        with tempfile.TemporaryDirectory() as tmp:
            slim_browser = _copy_slim_browser(Path(tmp) / "browser", keep=("forecast.wind.gfs",))
            data = slim_browser / "data"
            bundle = Path(tmp) / "bundle"
            target = Path(tmp) / "data"
            stage(data, bundle)
            shutil.copytree(data / "forecasts", target / "forecasts")
            (target / "forecasts/index.json").write_text(json.dumps({
                "datasets": dict.fromkeys(verify(data / "forecasts"))
            }), encoding="utf-8")
            restore(bundle, target)
            self.assertEqual((target / "forecasts/index.json").read_bytes(),
                             (data / "forecasts/index.json").read_bytes())
            next((bundle / "forecasts/runs").glob("*/*/manifest.json")).write_text("{}", encoding="utf-8")
            with self.assertRaises(ValueError):
                restore(bundle, target)
            self.assertEqual(len(verify(target / "forecasts")), 1)

    def test_restore_invalid_health_leaves_forecasts_untouched_and_uses_parse_utc(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            dest_browser = _copy_slim_browser(tmp_path / "dest", keep=("forecast.wind.gfs",))
            src_browser = _copy_slim_browser(tmp_path / "src", keep=("forecast.wind.gfs",))
            dest_data = dest_browser / "data"
            src_data = src_browser / "data"

            orig_ptr_bytes = (dest_data / "forecasts/latest/forecast.wind.gfs.json").read_bytes()
            orig_run = json.loads(orig_ptr_bytes)["current_run"]

            _advance_gfs_cycle(src_data / "forecasts", "20261215T0000Z")
            # Invalid health JSON must fail BEFORE swapping destination/forecasts
            (src_data / "operational-health.json").write_text('{"invalid": true}\n', encoding="utf-8")
            with self.assertRaises(ValueError):
                restore(src_data, dest_data)
            self.assertEqual((dest_data / "forecasts/latest/forecast.wind.gfs.json").read_bytes(), orig_ptr_bytes)
            self.assertEqual(
                json.loads((dest_data / "forecasts/latest/forecast.wind.gfs.json").read_bytes())["current_run"],
                orig_run,
            )

            # Fractional UTC timestamp (.500Z > Z chronologically even though '.' < 'Z' lexicographically)
            dest_health = json.loads((dest_data / "operational-health.json").read_text(encoding="utf-8"))
            dest_health["generated_at"] = "2026-12-15T22:14:01Z"
            (dest_data / "operational-health.json").write_text(json.dumps(dest_health), encoding="utf-8")
            src_health = dict(dest_health, generated_at="2026-12-15T22:14:01.500Z")
            (src_data / "operational-health.json").write_text(json.dumps(src_health), encoding="utf-8")

            restore(src_data, dest_data)
            self.assertEqual(
                json.loads((dest_data / "operational-health.json").read_text(encoding="utf-8"))["generated_at"],
                "2026-12-15T22:14:01.500Z",
            )
            self.assertEqual(
                json.loads((dest_data / "forecasts/latest/forecast.wind.gfs.json").read_text(encoding="utf-8"))["current_run"],
                "20261215T0000Z",
            )

    def test_verify_and_stage_reject_traversal_and_incomplete_checksums(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            # 1. previous_runs traversal escaping stage() output dir
            sandbox_in = tmp_path / "sandbox_in"
            raw_browser = _copy_slim_browser(sandbox_in / "raw", keep=("forecast.wind.gfs",))
            raw_data = raw_browser / "data"
            escaped_src = sandbox_in / "escaped_payload"
            escaped_src.mkdir(parents=True)
            (escaped_src / "manifest.json").write_text("{}\n", encoding="utf-8")
            manifest_sha = hashlib.sha256((escaped_src / "manifest.json").read_bytes()).hexdigest()
            (escaped_src / "checksums.sha256").write_text(f"{manifest_sha}  manifest.json\n", encoding="utf-8")

            ptr_path = raw_data / "forecasts/latest/forecast.wind.gfs.json"
            ptr = json.loads(ptr_path.read_text(encoding="utf-8"))
            ptr["previous_runs"] = [{"run_id": "../../../../escaped_payload"}]
            ptr_path.write_text(json.dumps(ptr), encoding="utf-8")

            sandbox_out = tmp_path / "sandbox_out"
            with self.assertRaisesRegex(ValueError, "Unsafe run identifier"):
                verify(raw_data / "forecasts")
            with self.assertRaisesRegex(ValueError, "Unsafe run identifier"):
                stage(raw_data, sandbox_out / "validated")
            self.assertFalse((sandbox_out / "escaped_payload").exists())

            # 2. Absolute path in previous_runs
            ptr["previous_runs"] = [{"run_id": str(escaped_src)}]
            ptr_path.write_text(json.dumps(ptr), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "Unsafe run identifier"):
                verify(raw_data / "forecasts")

            # 2b. Unsafe dataset identifier ('..' via latest/...json)
            dotdot_browser = _copy_slim_browser(tmp_path / "dotdot", keep=("forecast.wind.gfs",))
            dotdot_fc = dotdot_browser / "data/forecasts"
            idx_path = dotdot_fc / "index.json"
            idx_data = json.loads(idx_path.read_text(encoding="utf-8"))
            entry = idx_data["datasets"].pop("forecast.wind.gfs")
            idx_data["datasets"][".."] = entry
            idx_path.write_text(json.dumps(idx_data), encoding="utf-8")
            (dotdot_fc / "latest/forecast.wind.gfs.json").rename(dotdot_fc / "latest/...json")
            with self.assertRaises(ValueError):
                verify(dotdot_fc)

            # 3. Truncated checksums.sha256 (missing subsets)
            clean_browser = _copy_slim_browser(tmp_path / "clean", keep=("forecast.wind.gfs",))
            cs_path = next((clean_browser / "data/forecasts/runs").rglob("checksums.sha256"))
            manifest_line = [ln for ln in cs_path.read_text(encoding="utf-8").splitlines() if ln.endswith("  manifest.json")][0]
            cs_path.write_text(manifest_line + "\n", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "Incomplete checksum coverage"):
                verify(clean_browser / "data/forecasts")

            # 4. 0-arg CLI invocation exits non-zero with usage message
            zero_arg = subprocess.run(
                [sys.executable, "-B", "-m", "forecast.snapshot"],
                cwd=ROOT,
                capture_output=True,
                text=True,
            )
            self.assertNotEqual(zero_arg.returncode, 0)
            self.assertIn("Usage:", zero_arg.stderr)

    def test_stage_and_verify_block_symlinks_non_forecast_kinds_and_hash_tampering(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            secret = tmp_path / "SECRET_OUTSIDE_FILE.txt"
            secret.write_text("TOP_SECRET_OUTSIDE_CONTENT\n", encoding="utf-8")

            # 1. R2-F1: unlisted symlinks inside runs/<ds>/<run>/ and latest/ are NOT copied/exfiltrated by stage()
            src_browser = _copy_slim_browser(tmp_path / "src_sym", keep=("forecast.wind.gfs",))
            src_data = src_browser / "data"
            run_dir = next((src_data / "forecasts/runs/forecast.wind.gfs").iterdir())
            (run_dir / "leaked_secret.txt").symlink_to(secret)
            (src_data / "forecasts/latest/leaked_latest.txt").symlink_to(secret)
            (run_dir / "unchecksummed.json").write_text('{"smuggled": true}\n', encoding="utf-8")
            (src_data / "forecasts/latest/subdir").mkdir()
            (src_data / "forecasts/latest/subdir/injected.json").write_text('{"smuggled": true}\n', encoding="utf-8")

            staged = tmp_path / "staged"
            stage(src_data, staged)
            self.assertFalse((staged / "forecasts/runs/forecast.wind.gfs" / run_dir.name / "leaked_secret.txt").exists())
            self.assertFalse((staged / "forecasts/latest/leaked_latest.txt").exists())
            self.assertFalse((staged / "forecasts/runs/forecast.wind.gfs" / run_dir.name / "unchecksummed.json").exists())
            self.assertFalse((staged / "forecasts/latest/subdir").exists())
            self.assertEqual(verify(staged / "forecasts"), {"forecast.wind.gfs"})

            # 2. Symlinked index.json / pointer / operational-health.json are rejected
            sym_idx_browser = _copy_slim_browser(tmp_path / "sym_idx", keep=("forecast.wind.gfs",))
            outside_idx = tmp_path / "outside_index.json"
            outside_idx.write_bytes((sym_idx_browser / "data/forecasts/index.json").read_bytes())
            (sym_idx_browser / "data/forecasts/index.json").unlink()
            (sym_idx_browser / "data/forecasts/index.json").symlink_to(outside_idx)
            with self.assertRaises(ValueError):
                verify(sym_idx_browser / "data/forecasts")

            sym_health_browser = _copy_slim_browser(tmp_path / "sym_health", keep=("forecast.wind.gfs",))
            outside_health = tmp_path / "outside_health.json"
            outside_health.write_bytes((sym_health_browser / "data/operational-health.json").read_bytes())
            (sym_health_browser / "data/operational-health.json").unlink()
            (sym_health_browser / "data/operational-health.json").symlink_to(outside_health)
            with self.assertRaises(ValueError):
                stage(sym_health_browser / "data", tmp_path / "staged_bad_health")
            with self.assertRaises(ValueError):
                restore(sym_health_browser / "data", src_data)

            # 3. R2-F4: synthetic=False with data_kind='observation' or 'astronomical' is rejected by verify()
            for bad_kind in ("observation", "astronomical"):
                kind_browser = _copy_slim_browser(tmp_path / f"kind_{bad_kind}", keep=("forecast.wind.gfs",))
                fc_root = kind_browser / "data/forecasts"
                idx_p = fc_root / "index.json"
                idx = json.loads(idx_p.read_text(encoding="utf-8"))
                idx["datasets"]["forecast.wind.gfs"]["data_kind"] = bad_kind
                idx["datasets"]["forecast.wind.gfs"]["synthetic"] = False
                idx_p.write_text(json.dumps(idx), encoding="utf-8")

                r_dir = next((fc_root / "runs/forecast.wind.gfs").iterdir())
                m_path = r_dir / "manifest.json"
                man = json.loads(m_path.read_text(encoding="utf-8"))
                man["data_kind"] = bad_kind
                man["synthetic"] = False
                lines = []
                for info in man["subsets"].values():
                    sub_p = r_dir / info["path"]
                    sub = json.loads(sub_p.read_text(encoding="utf-8"))
                    sub["data_kind"] = bad_kind
                    sub["synthetic"] = False
                    raw_sub = (json.dumps(sub, separators=(",", ":")) + "\n").encode("utf-8")
                    sub_p.write_bytes(raw_sub)
                    sha = hashlib.sha256(raw_sub).hexdigest()
                    info["sha256"] = sha
                    info["bytes"] = len(raw_sub)
                    lines.append(f"{sha}  {info['path']}")
                raw_man = (json.dumps(man, indent=2) + "\n").encode("utf-8")
                m_path.write_bytes(raw_man)
                lines.append(f"{hashlib.sha256(raw_man).hexdigest()}  manifest.json")
                (r_dir / "checksums.sha256").write_text("\n".join(sorted(lines)) + "\n", encoding="utf-8")

                with self.assertRaisesRegex(ValueError, "Non-forecast"):
                    verify(fc_root)

            # 4. Subset metadata sha256 mismatch inside manifest.json is rejected even when checksums.sha256 matches disk
            tamper_browser = _copy_slim_browser(tmp_path / "tamper_meta", keep=("forecast.wind.gfs",))
            t_dir = next((tamper_browser / "data/forecasts/runs/forecast.wind.gfs").iterdir())
            tm_path = t_dir / "manifest.json"
            tman = json.loads(tm_path.read_text(encoding="utf-8"))
            tman["subsets"]["harbor"]["sha256"] = "0" * 64
            raw_tman = (json.dumps(tman, indent=2) + "\n").encode("utf-8")
            tm_path.write_bytes(raw_tman)
            tlines = []
            for ln in (t_dir / "checksums.sha256").read_text(encoding="utf-8").splitlines():
                if ln.endswith("  manifest.json"):
                    tlines.append(f"{hashlib.sha256(raw_tman).hexdigest()}  manifest.json")
                elif ln.strip():
                    tlines.append(ln)
            (t_dir / "checksums.sha256").write_text("\n".join(sorted(tlines)) + "\n", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "sha256 mismatch"):
                verify(tamper_browser / "data/forecasts")

            # 5. pages_snapshot hardening: reject './staging/...' and missing root dir in digest()
            with self.assertRaises(ValueError):
                pages_snapshot._validate_relpath("./staging/index.html", allow_staging=False)
            with self.assertRaises(FileNotFoundError):
                pages_snapshot.digest(tmp_path / "does_not_exist")

    def test_only_the_verified_release_can_write_pages(self):
        checkout_pin = "actions/checkout@d23441a48e516b6c34aea4fa41551a30e30af803"
        python_pin = "actions/setup-python@ece7cb06caefa5fff74198d8649806c4678c61a1"

        for name in ("catalog-health", "forecast-refresh", "forecast-monitor"):
            workflow = (ROOT / ".github/workflows" / f"{name}.yml").read_text(encoding="utf-8")
            self.assertNotIn("schedule:", workflow)
            self.assertNotIn("pages: write", workflow)
            self.assertNotIn("id-token: write", workflow)
            self.assertNotIn("environment:", workflow)
            self.assertNotIn("actions/deploy-pages", workflow)
            self.assertNotIn("actions/upload-pages-artifact", workflow)
            self.assertIn("actions/upload-artifact", workflow)
            self.assertIn("candidate-${{ github.run_id }}-${{ github.run_attempt }}", workflow)

        release = (ROOT / ".github/workflows/catalog-pages.yml").read_text(encoding="utf-8")
        self.assertIn("needs: [preview, approve]", release)
        self.assertIn("name: github-pages", release)
        self.assertIn("name: catalog-production", release)
        self.assertIn("wait-artifact", release)
        self.assertIn("verified-preview-${{ github.run_attempt }}", release)
        self.assertIn("selected-${{ github.run_attempt }}", release)
        self.assertIn("release-${{ github.run_attempt }}", release)
        self.assertIn(checkout_pin, release)
        self.assertIn(python_pin, release)
        self.assertNotIn("actions/checkout@v", release)
        self.assertNotIn("actions/setup-python@v", release)

        publish_section = release[release.index("\n  publish:"):]
        self.assertLess(
            publish_section.index("name: Setup Pages"),
            publish_section.index("name: Guard production head and live preview state"),
        )
        self.assertLess(
            publish_section.index("name: Wait for selected Pages artifact"),
            publish_section.index("name: Guard production head and live preview state"),
        )
        self.assertLess(
            publish_section.index("name: Guard production head and live preview state"),
            publish_section.index("name: Deploy selected catalog to GitHub Pages"),
        )
        self.assertIn(
            "if: failure() && steps.guard.outcome == 'success' && (steps.deploy.outcome == 'success' || steps.deploy.outcome == 'failure')",
            publish_section,
        )
        self.assertIn("id: wait_restore", publish_section)
        self.assertIn(
            "if: failure() && steps.recovery.outputs.restore == 'true' && steps.wait_restore.outcome == 'success'",
            publish_section,
        )

        checks = (ROOT / ".github/workflows/catalog-check.yml").read_text(encoding="utf-8")
        self.assertIn("name: catalog-${{ matrix.check }}", checks)
        self.assertIn("check: [schema, integrity, geospatial, publication, build]", checks)
        self.assertIn(checkout_pin, checks)
        self.assertIn(python_pin, checks)
        self.assertNotIn("actions/checkout@v", checks)
        self.assertNotIn("actions/setup-python@v", checks)
        self.assertIn("scripts/verify-preview.sh", checks)

        publisher = (ROOT / "scripts/catalog-pages.sh").read_text(encoding="utf-8")
        self.assertLess(publisher.index("capture prior"), publisher.index("cp -R prior preview"))
        self.assertIn("verify preview", publisher)
        self.assertIn("wait-artifact)", publisher)
        self.assertIn("preserve_live_baseline", publisher)
        self.assertIn('printf \'%s-production\\n\' "$run" > candidate/publication.txt', publisher)
        self.assertIn('wait_for "$run-production"', publisher)
        self.assertNotIn("STAGING^{tree}", publisher)
        self.assertNotIn("refs/heads/staging", publisher)
        self.assertNotIn("refs/heads/development", publisher)

    def test_pages_snapshot_tolerates_optional_404_excludes_staging_and_requires_core_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            live = _copy_slim_browser(tmp_path / "live", keep=("forecast.wind.gfs",))
            (live / "data" / "observations.json").write_text('{"schema_version":1,"enabled":false,"stations":[]}\n', encoding="utf-8")
            (live / "staging").mkdir()
            (live / "staging" / "index.html").write_text("stale staging", encoding="utf-8")

            handler = partial(_QuietHandler, directory=str(live))
            with ThreadingHTTPServer(("127.0.0.1", 0), handler) as server:
                thread = Thread(target=server.serve_forever, daemon=True)
                thread.start()
                base_url = f"http://127.0.0.1:{server.server_port}/"
                try:
                    tracked_with_new = pages_snapshot._tracked_browser_files() | {"maps/unreleased-module.mjs"}
                    prior = tmp_path / "prior"
                    with patch.object(pages_snapshot, "URL", base_url), \
                         patch.object(pages_snapshot, "_tracked_browser_files", return_value=tracked_with_new), \
                         patch.dict("os.environ", {"PAGES_URL": ""}):
                        pages_snapshot.snapshot(prior)
                        self.assertTrue((prior / "index.html").is_file())
                        self.assertTrue((prior / "data" / "catalog.json").is_file())
                        self.assertTrue((prior / "data" / "observations.json").is_file())
                        self.assertTrue((prior / "data" / "forecasts" / "index.json").is_file())
                        self.assertFalse((prior / "maps" / "unreleased-module.mjs").exists())
                        self.assertFalse((prior / "staging").exists())
                        pages_snapshot.verify(prior, retries=1, delay=0)

                        # Core required files MUST fail on HTTP 404
                        for core_rel in ("index.html", "data/catalog.json", "data/forecasts/index.json"):
                            target = live / core_rel
                            backup = target.read_bytes()
                            target.unlink()
                            try:
                                bad_out = tmp_path / f"bad-{core_rel.replace('/', '_')}"
                                with self.assertRaises(HTTPError):
                                    pages_snapshot.snapshot(bad_out)
                            finally:
                                target.write_bytes(backup)
                finally:
                    server.shutdown()
                    thread.join(timeout=5)

    def test_catalog_pages_script_preserves_newer_live_cycle_and_supports_rollback(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            remote = tmp_path / "remote.git"
            workdir = tmp_path / "work"
            live_initial = tmp_path / "live-initial"
            out_file = tmp_path / "github_output.txt"

            workdir.mkdir()
            _copy_slim_browser(workdir / "browser", keep=("forecast.wind.gfs",))
            (workdir / "browser" / "data" / "observations.json").write_text(
                '{"schema_version":1,"enabled":false,"stations":[]}\n', encoding="utf-8"
            )
            sha = _init_git_repo_with_remote(workdir, remote)

            # Live Pages starts with a newer verified forecast cycle and newer non-outage health report
            shutil.copytree(workdir / "browser", live_initial)
            _advance_gfs_cycle(live_initial / "data" / "forecasts", "20261215T0000Z")
            live_health_path = live_initial / "data" / "operational-health.json"
            live_health = json.loads(live_health_path.read_text(encoding="utf-8"))
            live_health["generated_at"] = "2026-12-15T22:14:01Z"
            live_health_path.write_text(json.dumps(live_health, indent=2) + "\n", encoding="utf-8")

            handler_cls = type("LiveHandler", (_SwitchableRootHandler,), {"root_dir": str(live_initial)})
            with ThreadingHTTPServer(("127.0.0.1", 0), handler_cls) as server:
                thread = Thread(target=server.serve_forever, daemon=True)
                thread.start()
                env = os.environ.copy()
                env.update({
                    "PATH": str(Path(sys.executable).parent) + os.pathsep + env.get("PATH", ""),
                    "PYTHONPATH": str(ROOT),
                    "PAGES_URL": f"http://127.0.0.1:{server.server_port}",
                    "CATALOG_GIT_REMOTE": str(remote),
                    "GITHUB_SHA": sha,
                    "GITHUB_RUN_ID": "42",
                    "GITHUB_RUN_ATTEMPT": "1",
                    "GITHUB_OUTPUT": str(out_file),
                    "PAGES_WAIT_ATTEMPTS": "2",
                    "PAGES_WAIT_INTERVAL": "0",
                    "PAGES_VERIFY_RETRIES": "1",
                    "PAGES_VERIFY_DELAY": "0",
                    "PAGES_SETTLE_SECONDS": "0",
                })
                script = str(ROOT / "scripts" / "catalog-pages.sh")
                try:
                    # 1. preview: captures prior, preserves newer live cycle, builds preview & candidate
                    subprocess.run(["bash", script, "preview"], cwd=workdir, env=env, check=True)
                    cand_idx = json.loads((workdir / "candidate/data/forecasts/index.json").read_text(encoding="utf-8"))
                    self.assertEqual(cand_idx["datasets"]["forecast.wind.gfs"]["current_run"], "20261215T0000Z")
                    cand_health = json.loads((workdir / "candidate/data/operational-health.json").read_text(encoding="utf-8"))
                    self.assertEqual(cand_health["generated_at"], "2026-12-15T22:14:01Z")
                    self.assertEqual((workdir / "preview/publication.txt").read_text(encoding="utf-8").strip(), "42-1-preview")
                    self.assertEqual((workdir / "preview/staging/publication.txt").read_text(encoding="utf-8").strip(), f"{sha}-staging")
                    self.assertEqual((workdir / "candidate/publication.txt").read_text(encoding="utf-8").strip(), "42-1-production")
                    self.assertIn(f"digest={pages_snapshot.digest(workdir / 'candidate')}", out_file.read_text(encoding="utf-8"))

                    # 2. Simulate deploying preview -> staged & guard pass
                    handler_cls.root_dir = str(workdir / "preview")
                    subprocess.run(["bash", script, "staged"], cwd=workdir, env=env, check=True)
                    subprocess.run(["bash", script, "guard"], cwd=workdir, env=env, check=True)

                    # 3. Simulate deploying candidate -> verify passes
                    handler_cls.root_dir = str(workdir / "candidate")
                    subprocess.run(["bash", script, "verify"], cwd=workdir, env=env, check=True)

                    # Lost deployment response. The same approved bytes can finish in place.
                    env["DIGEST"] = pages_snapshot.digest(workdir / "candidate")
                    subprocess.run(["bash", script, "confirm"], cwd=workdir, env=env, check=True)
                    # Only this run's preview may briefly lag after the live byte check.
                    curl = workdir / "curl"
                    curl.write_text(
                        '#!/bin/bash\n'
                        'if [[ "$*" == *"publication.txt?run="* ]]; then\n'
                        '  count=$(cat marker-count 2>/dev/null || echo 0)\n'
                        '  echo $((count+1)) > marker-count\n'
                        '  if [[ $count == 1 || "$MODE" == persistent && $count -gt 1 ]]; then\n'
                        '    echo "$INJECT"; exit 0\n'
                        '  fi\n'
                        'fi\n'
                        'exec "$REAL_CURL" "$@"\n'
                    )
                    curl.chmod(0o755)
                    probe = dict(env, PATH=str(workdir) + os.pathsep + env["PATH"],
                                 REAL_CURL=shutil.which("curl"), INJECT="42-1-preview", MODE="once")
                    for marker, mode, success, reads in [
                        ("42-1-preview", "once", True, 3),
                        ("42-1-preview", "persistent", False, 4),
                        ("43-1-production", "once", False, 2),
                    ]:
                        counter = workdir / "marker-count"
                        counter.write_text("0")
                        result = subprocess.run(["bash", script, "verify"], cwd=workdir,
                                                env=dict(probe, INJECT=marker, MODE=mode))
                        self.assertEqual(result.returncode == 0, success)
                        self.assertEqual(int(counter.read_text()), reads)
                    wrong = dict(env, DIGEST="0" * 64)
                    self.assertNotEqual(subprocess.call(["bash", script, "confirm"], cwd=workdir, env=wrong), 0)
                    self.assertFalse(subprocess.check_output(["git", "ls-remote", str(remote), "refs/tags/production-hold"]))

                    # 4. Simulate post-deploy failure -> tags production-hold, requests restore, blocks new guard
                    out_file.write_text("", encoding="utf-8")
                    subprocess.run(["bash", script, "failed"], cwd=workdir, env=env, check=True)
                    self.assertIn("restore=true", out_file.read_text(encoding="utf-8"))
                    hold_ref = subprocess.check_output(
                        ["git", "ls-remote", str(remote), "refs/tags/production-hold"],
                        text=True,
                    ).strip()
                    self.assertTrue(hold_ref.startswith(sha))
                    blocked = subprocess.run(["bash", script, "guard"], cwd=workdir, env=env)
                    self.assertNotEqual(blocked.returncode, 0)

                    # A newer publication can never be replaced by this run.
                    out_file.write_text("", encoding="utf-8")
                    (workdir / "candidate/publication.txt").write_text("99-1-production\n", encoding="utf-8")
                    self.assertNotEqual(subprocess.call(["bash", script, "failed"], cwd=workdir, env=env), 0)
                    self.assertNotIn("restore=true", out_file.read_text(encoding="utf-8"))

                    # 5. Simulate restoring verified-preview -> restored passes
                    handler_cls.root_dir = str(workdir / "preview")
                    subprocess.run(["bash", script, "restored"], cwd=workdir, env=env, check=True)
                finally:
                    server.shutdown()
                    thread.join(timeout=5)

    def test_failed_rollback_succeeds_with_release_candidate_and_expired_prior(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            remote = tmp_path / "remote.git"
            workdir = tmp_path / "work"
            out_file = tmp_path / "github_output.txt"
            workdir.mkdir()

            # Expired Dec 14 baseline in prior, plus forecast/release-candidate.json present
            _copy_slim_browser(workdir / "prior", keep=("forecast.wind.gfs",))
            shutil.copytree(workdir / "prior", workdir / "preview")
            (workdir / "preview/publication.txt").write_text("77-1-preview\n", encoding="utf-8")
            live_broken = tmp_path / "live-broken"
            shutil.copytree(workdir / "prior", live_broken)
            (live_broken / "publication.txt").write_text("77-1-production\n", encoding="utf-8")

            (workdir / "forecast").mkdir()
            (workdir / "forecast/release-candidate.json").write_text('{"run": 1}\n', encoding="utf-8")
            sha = _init_git_repo_with_remote(workdir, remote)

            handler = partial(_QuietHandler, directory=str(live_broken))
            with ThreadingHTTPServer(("127.0.0.1", 0), handler) as server:
                thread = Thread(target=server.serve_forever, daemon=True)
                thread.start()
                env = os.environ.copy()
                env.update({
                    "PATH": str(Path(sys.executable).parent) + os.pathsep + env.get("PATH", ""),
                    "PYTHONPATH": str(ROOT),
                    "PAGES_URL": f"http://127.0.0.1:{server.server_port}",
                    "CATALOG_GIT_REMOTE": str(remote),
                    "GITHUB_SHA": sha,
                    "GITHUB_RUN_ID": "77",
                    "GITHUB_RUN_ATTEMPT": "1",
                    "GITHUB_OUTPUT": str(out_file),
                    "PAGES_VERIFY_RETRIES": "1",
                    "PAGES_VERIFY_DELAY": "0",
                    "PAGES_SETTLE_SECONDS": "0",
                })
                script = str(ROOT / "scripts" / "catalog-pages.sh")
                try:
                    res = subprocess.run(
                        ["bash", script, "failed"],
                        cwd=workdir,
                        env=env,
                        capture_output=True,
                        text=True,
                    )
                    self.assertEqual(res.returncode, 0, res.stderr)
                    self.assertIn("restore=true", out_file.read_text(encoding="utf-8"))
                    hold_ref = subprocess.check_output(
                        ["git", "ls-remote", str(remote), "refs/tags/production-hold"],
                        text=True,
                    ).strip()
                    self.assertTrue(hold_ref.startswith(sha))
                finally:
                    server.shutdown()
                    thread.join(timeout=5)

    def test_guard_fails_closed_when_hold_lookup_errors(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            remote = tmp_path / "remote.git"
            workdir = tmp_path / "work"
            bin_dir = tmp_path / "bin"
            workdir.mkdir()
            bin_dir.mkdir()

            sha = _init_git_repo_with_remote(workdir, remote)
            subprocess.run(
                ["git", "push", "origin", f"{sha}:refs/tags/production-hold"],
                cwd=workdir,
                check=True,
                stderr=subprocess.DEVNULL,
            )

            real_git = shutil.which("git")
            fake_git = bin_dir / "git"
            fake_git.write_text(
                f"#!/usr/bin/env bash\n"
                f"if [[ \"${{1:-}}\" == \"ls-remote\" && \"${{3:-}}\" == \"refs/tags/production-hold\" ]]; then\n"
                f"  echo 'fatal: simulated transient git network error' >&2\n"
                f"  exit 128\n"
                f"fi\n"
                f"exec {real_git!r} \"$@\"\n",
                encoding="utf-8",
            )
            fake_git.chmod(0o755)

            env = os.environ.copy()
            env.update({
                "PATH": f"{bin_dir}{os.pathsep}{Path(sys.executable).parent}{os.pathsep}{env.get('PATH', '')}",
                "PYTHONPATH": str(ROOT),
                "CATALOG_GIT_REMOTE": str(remote),
                "GITHUB_SHA": sha,
            })
            script = str(ROOT / "scripts" / "catalog-pages.sh")
            res = subprocess.run(
                ["bash", script, "guard"],
                cwd=workdir,
                env=env,
                capture_output=True,
                text=True,
            )
            self.assertNotEqual(res.returncode, 0)
            self.assertIn("simulated transient git network error", res.stderr)

    def test_wait_artifact_handles_single_duplicate_and_timeout(self):
        script = str(ROOT / "scripts" / "catalog-pages.sh")
        with tempfile.TemporaryDirectory() as tmp:
            bin_dir = Path(tmp) / "bin"
            bin_dir.mkdir()
            fake_gh = bin_dir / "gh"
            fake_gh.write_text(
                "#!/usr/bin/env bash\nprintf '%s\\n' \"$MOCK_GH_JSON\"\n",
                encoding="utf-8",
            )
            fake_gh.chmod(0o755)
            base_env = os.environ.copy()
            base_env.update({
                "PATH": f"{bin_dir}{os.pathsep}{base_env.get('PATH', '')}",
                "GITHUB_REPOSITORY": "Town-of-Provincetown/data-catalog",
                "GITHUB_RUN_ID": "999",
                "ARTIFACT_WAIT_ATTEMPTS": "2",
                "ARTIFACT_WAIT_INTERVAL": "0",
            })

            # Exactly 1 non-expired artifact -> passes
            env_ok = dict(base_env, MOCK_GH_JSON=json.dumps({
                "artifacts": [
                    {"name": "selected-1", "expired": False},
                    {"name": "selected-1", "expired": True},
                ]
            }))
            ok = subprocess.run(["bash", script, "wait-artifact", "selected-1"], env=env_ok, capture_output=True, text=True)
            self.assertEqual(ok.returncode, 0, ok.stderr)

            # Duplicate (>1) non-expired artifacts -> fails fast
            env_dup = dict(base_env, MOCK_GH_JSON=json.dumps({
                "artifacts": [
                    {"name": "selected-1", "expired": False},
                    {"name": "selected-1", "expired": False},
                ]
            }))
            dup = subprocess.run(["bash", script, "wait-artifact", "selected-1"], env=env_dup, capture_output=True, text=True)
            self.assertNotEqual(dup.returncode, 0)
            self.assertIn("Multiple artifacts", dup.stderr)

            # Zero matching artifacts -> fails on timeout
            env_zero = dict(base_env, MOCK_GH_JSON=json.dumps({"artifacts": []}))
            zero = subprocess.run(["bash", script, "wait-artifact", "selected-1"], env=env_zero, capture_output=True, text=True)
            self.assertNotEqual(zero.returncode, 0)
            self.assertIn("Timed out", zero.stderr)

    def test_preserve_live_baseline_ignores_prior_health_missing_simulated_outage(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            remote = tmp_path / "remote.git"
            workdir = tmp_path / "work"
            live_initial = tmp_path / "live-initial"
            workdir.mkdir()
            _copy_slim_browser(workdir / "browser", keep=("forecast.wind.gfs",))
            (workdir / "browser/data/observations.json").write_text(
                '{"schema_version":1,"enabled":false,"stations":[]}\n', encoding="utf-8"
            )
            sha = _init_git_repo_with_remote(workdir, remote)

            shutil.copytree(workdir / "browser", live_initial)
            browser_health = json.loads((workdir / "browser/data/operational-health.json").read_text(encoding="utf-8"))
            live_health_path = live_initial / "data/operational-health.json"
            live_health = json.loads(live_health_path.read_text(encoding="utf-8"))
            live_health["generated_at"] = "2026-12-15T22:14:01Z"
            live_health.pop("simulated_outage", None)
            live_health_path.write_text(json.dumps(live_health, indent=2) + "\n", encoding="utf-8")

            handler = partial(_QuietHandler, directory=str(live_initial))
            with ThreadingHTTPServer(("127.0.0.1", 0), handler) as server:
                thread = Thread(target=server.serve_forever, daemon=True)
                thread.start()
                env = os.environ.copy()
                env.update({
                    "PATH": str(Path(sys.executable).parent) + os.pathsep + env.get("PATH", ""),
                    "PYTHONPATH": str(ROOT),
                    "PAGES_URL": f"http://127.0.0.1:{server.server_port}",
                    "CATALOG_GIT_REMOTE": str(remote),
                    "GITHUB_SHA": sha,
                    "GITHUB_RUN_ID": "88",
                    "GITHUB_RUN_ATTEMPT": "1",
                    "PAGES_VERIFY_RETRIES": "1",
                    "PAGES_VERIFY_DELAY": "0",
                    "PAGES_SETTLE_SECONDS": "0",
                })
                script = str(ROOT / "scripts" / "catalog-pages.sh")
                try:
                    subprocess.run(["bash", script, "preview"], cwd=workdir, env=env, check=True)
                    cand_health = json.loads((workdir / "candidate/data/operational-health.json").read_text(encoding="utf-8"))
                    self.assertEqual(cand_health["generated_at"], browser_health["generated_at"])
                    self.assertIs(cand_health["simulated_outage"], False)
                finally:
                    server.shutdown()
                    thread.join(timeout=5)

    def test_stage_and_restore_refuse_symlinked_output_and_destination_targets(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            src_browser = _copy_slim_browser(tmp_path / "src", keep=("forecast.wind.gfs",))
            src_data = src_browser / "data"
            _advance_gfs_cycle(src_data / "forecasts", "20261215T0000Z")
            src_health = json.loads((src_data / "operational-health.json").read_text(encoding="utf-8"))
            src_health["generated_at"] = "2026-12-15T22:14:01Z"
            (src_data / "operational-health.json").write_text(json.dumps(src_health), encoding="utf-8")

            # 1. stage(): symlinked output/forecasts raises ValueError without touching external target
            victim_stage_dir = tmp_path / "victim_stage_forecasts"
            victim_stage_dir.mkdir()
            stage_out = tmp_path / "stage_out_sym_fc"
            stage_out.mkdir()
            (stage_out / "forecasts").symlink_to(victim_stage_dir)
            with self.assertRaises(ValueError):
                stage(src_data, stage_out)
            self.assertEqual(list(victim_stage_dir.iterdir()), [])
            self.assertFalse((stage_out / "operational-health.json").exists())

            # 2. stage(): symlinked output/operational-health.json raises ValueError before mkdir/writes
            victim_stage_health = tmp_path / "victim_stage_health.json"
            victim_stage_health.write_text('{"sentinel": true}\n', encoding="utf-8")
            stage_out_h = tmp_path / "stage_out_sym_health"
            stage_out_h.mkdir()
            (stage_out_h / "operational-health.json").symlink_to(victim_stage_health)
            with self.assertRaises(ValueError):
                stage(src_data, stage_out_h)
            self.assertEqual(victim_stage_health.read_text(encoding="utf-8"), '{"sentinel": true}\n')
            self.assertFalse((stage_out_h / "forecasts").exists())

            # 3. restore(): symlinked destination/forecasts raises ValueError without touching external target
            dest_sym_fc = _copy_slim_browser(tmp_path / "dest_sym_fc", keep=("forecast.wind.gfs",))
            dest_fc_data = dest_sym_fc / "data"
            victim_dest_fc = tmp_path / "victim_dest_forecasts"
            shutil.move(str(dest_fc_data / "forecasts"), str(victim_dest_fc))
            (dest_fc_data / "forecasts").symlink_to(victim_dest_fc)
            victim_ptr_before = (victim_dest_fc / "latest/forecast.wind.gfs.json").read_bytes()
            dest_health_before = (dest_fc_data / "operational-health.json").read_bytes()
            with self.assertRaises(ValueError):
                restore(src_data, dest_fc_data)
            self.assertTrue((dest_fc_data / "forecasts").is_symlink())
            self.assertEqual((victim_dest_fc / "latest/forecast.wind.gfs.json").read_bytes(), victim_ptr_before)
            self.assertEqual((dest_fc_data / "operational-health.json").read_bytes(), dest_health_before)

            # 4. restore(): symlinked destination/operational-health.json raises ValueError without touching target
            dest_sym_h = _copy_slim_browser(tmp_path / "dest_sym_h", keep=("forecast.wind.gfs",))
            dest_h_data = dest_sym_h / "data"
            victim_dest_health = tmp_path / "victim_dest_health.json"
            victim_dest_health.write_bytes((dest_h_data / "operational-health.json").read_bytes())
            victim_health_before = victim_dest_health.read_bytes()
            dest_fc_ptr_before = (dest_h_data / "forecasts/latest/forecast.wind.gfs.json").read_bytes()
            (dest_h_data / "operational-health.json").unlink()
            (dest_h_data / "operational-health.json").symlink_to(victim_dest_health)
            with self.assertRaises(ValueError):
                restore(src_data, dest_h_data)
            self.assertTrue((dest_h_data / "operational-health.json").is_symlink())
            self.assertEqual(victim_dest_health.read_bytes(), victim_health_before)
            self.assertEqual((dest_h_data / "forecasts/latest/forecast.wind.gfs.json").read_bytes(), dest_fc_ptr_before)


class ProductionHealthTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name) / 'candidate'
        self.preview = Path(tmp.name) / 'preview'
        for directory, report in [(self.root, b'new'), (self.preview, b'old')]:
            (directory / 'data').mkdir(parents=True)
            (directory / pages_snapshot.HEALTH).write_bytes(report)
        (self.root / 'publication.txt').write_bytes(b'42-production')
        (self.root / 'index.html').write_bytes(b'index')

    def run_probe(self, reports, markers=None, indexes=None, pointers=None):
        replies = {
            pages_snapshot.HEALTH: iter(reports),
            'publication.txt': iter(markers or [b'42-production'] * 300),
            'index.html': iter(indexes or [b'index'] * 3),
        }
        for name, values in (pointers or {}).items():
            for root, value in [(self.root, b'new'), (self.preview, b'old')]:
                (root / name).parent.mkdir(parents=True, exist_ok=True)
                (root / name).write_bytes(value)
            replies[name] = iter(values)
        with patch.dict(os.environ, PAGES_VERIFY_RETRIES='1'), \
                patch.object(pages_snapshot.time, 'sleep'), \
                patch.object(pages_snapshot, 'fetch', side_effect=lambda n: next(replies[n])):
            pages_snapshot.verify_settled(self.root, self.preview)

    def test_delayed_health_requires_complete_recheck(self):
        self.run_probe([b'old', b'old', b'new', b'new'])
        with self.assertRaisesRegex(ValueError, 'index.html'):
            self.run_probe([b'old', b'new', b'new'], indexes=[b'index', b'damaged'])

    def test_never_accept_old_unknown_or_mixed_release(self):
        with self.assertRaisesRegex(ValueError, '1200 seconds'):
            self.run_probe([b'old'] * 241)
        with self.assertRaisesRegex(ValueError, 'observed=' + hashlib.sha256(b'bad').hexdigest()):
            self.run_probe([b'bad'])
        with self.assertRaisesRegex(ValueError, 'Unexpected bytes'):
            self.run_probe([b'old', b'bad'])
        with self.assertRaisesRegex(ValueError, 'Publication changed'):
            self.run_probe([b'old'], markers=[b'42-production', b'43-production'])
        with self.assertRaisesRegex(ValueError, 'index.html'):
            self.run_probe([b'old'], indexes=[b'damaged'])

    def test_hrrr_and_spatial_pointers_settle_independently(self):
        pressure = 'data/forecasts/latest/forecast.pressure.hrrr.json'
        spatial = 'data/forecasts/spatial/latest.json'
        pointers = {pressure: [b'old', b'new', b'new'], spatial: [b'old', b'old', b'new', b'new']}
        self.run_probe([b'new', b'new'], pointers=pointers)
        with self.assertRaisesRegex(ValueError, 'Unexpected bytes'):
            self.run_probe([b'new'], pointers={**pointers, spatial: [b'old', b'unknown']})
        with self.assertRaisesRegex(ValueError, '1200 seconds'):
            self.run_probe([b'new'], pointers={**pointers, spatial: [b'old'] * 241})
        with self.assertRaisesRegex(ValueError, 'index.html'):
            self.run_probe([b'new'], pointers=pointers, indexes=[b'bad'])

    def test_immutable_runs_never_get_preview_extension(self):
        name = 'data/forecasts/runs/forecast.wind.hrrr/20261223T1800Z/manifest.json'
        with self.assertRaisesRegex(ValueError, 'Publication differs'):
            self.run_probe([b'new'], pointers={name: [b'old']})

    def test_waits_through_a_full_cache_lifetime(self):
        # The holds on December 27 had exact old bytes for more than 11 minutes.
        pointer = 'data/forecasts/latest/forecast.wind.gfs.json'
        self.run_probe([b'new'] * 2, pointers={pointer: [b'old'] * 150 + [b'new'] * 2})

    def test_old_copy_from_another_edge_restarts_the_wait(self):
        pointer = 'data/forecasts/latest/forecast.wind.gfs.json'
        self.run_probe([b'new'] * 3, pointers={pointer: [b'old', b'new', b'old', b'new', b'new']})
        with self.assertRaisesRegex(ValueError, 'Publication differs'):
            self.run_probe([b'new'] * 3, pointers={pointer: [b'old', b'new', b'bad']})

    def test_only_this_releases_previous_marker_may_reappear(self):
        (self.preview / 'publication.txt').write_bytes(b'42-preview')
        self.run_probe([b'old', b'old', b'new', b'new'],
                       markers=[b'42-production', b'42-preview', b'42-production', b'42-production'])
        with self.assertRaisesRegex(ValueError, 'Publication changed'):
            self.run_probe([b'old'], markers=[b'42-production', b'41-preview'])

    def test_passes_share_one_deadline(self):
        with patch.dict(os.environ, PAGES_DEADLINE='1'):
            with self.assertRaisesRegex(ValueError, 'after 0 seconds'):
                self.run_probe([b'old'])
