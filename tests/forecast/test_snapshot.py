from datetime import datetime, timedelta, timezone
from functools import partial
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


class ForecastSnapshotTests(unittest.TestCase):
    def test_restore_and_reject_corruption(self):
        with tempfile.TemporaryDirectory() as tmp:
            data = ROOT / "browser/data"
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
            self.assertEqual(len(verify(target / "forecasts")), 11)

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
        self.assertNotIn("STAGING^{tree}", publisher)
        self.assertNotIn("refs/heads/staging", publisher)
        self.assertNotIn("refs/heads/development", publisher)

    def test_pages_snapshot_tolerates_optional_404_excludes_staging_and_requires_core_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            live = tmp_path / "live"
            shutil.copytree(ROOT / "browser", live)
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

            subprocess.run(["git", "init", "--bare", "-b", "production", str(remote)], check=True, stdout=subprocess.DEVNULL)
            workdir.mkdir()
            shutil.copytree(ROOT / "browser", workdir / "browser")
            (workdir / "browser" / "data" / "observations.json").write_text(
                '{"schema_version":1,"enabled":false,"stations":[]}\n', encoding="utf-8"
            )
            subprocess.run(["git", "init", "-b", "production"], cwd=workdir, check=True, stdout=subprocess.DEVNULL)
            subprocess.run(["git", "config", "user.email", "test@example.invalid"], cwd=workdir, check=True)
            subprocess.run(["git", "config", "user.name", "Test Runner"], cwd=workdir, check=True)
            (workdir / "marker.txt").write_text("code-only-pr\n", encoding="utf-8")
            subprocess.run(["git", "add", "marker.txt"], cwd=workdir, check=True)
            subprocess.run(["git", "commit", "-m", "test production commit"], cwd=workdir, check=True, stdout=subprocess.DEVNULL)
            sha = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=workdir, text=True).strip()
            subprocess.run(["git", "remote", "add", "origin", str(remote)], cwd=workdir, check=True)
            subprocess.run(["git", "push", "origin", "HEAD:refs/heads/production"], cwd=workdir, check=True, stderr=subprocess.DEVNULL)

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
                    self.assertEqual((workdir / "candidate/publication.txt").read_text(encoding="utf-8").strip(), f"{sha}-production")
                    self.assertIn(f"digest={pages_snapshot.digest(workdir / 'candidate')}", out_file.read_text(encoding="utf-8"))

                    # 2. Simulate deploying preview -> staged & guard pass
                    handler_cls.root_dir = str(workdir / "preview")
                    subprocess.run(["bash", script, "staged"], cwd=workdir, env=env, check=True)
                    subprocess.run(["bash", script, "guard"], cwd=workdir, env=env, check=True)

                    # 3. Simulate deploying candidate -> verify passes
                    handler_cls.root_dir = str(workdir / "candidate")
                    subprocess.run(["bash", script, "verify"], cwd=workdir, env=env, check=True)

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

                    # 5. Simulate restoring verified-preview -> restored passes
                    handler_cls.root_dir = str(workdir / "preview")
                    subprocess.run(["bash", script, "restored"], cwd=workdir, env=env, check=True)
                finally:
                    server.shutdown()
                    thread.join(timeout=5)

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
