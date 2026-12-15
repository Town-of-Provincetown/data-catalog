"""Exercise the private Railway jobs without a network, bucket or production writes."""

import hashlib
import io
import json
import shutil
import subprocess
import tempfile
import unittest
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import Mock, patch

from deploy.railway.catalog import review, worker


class RailwayJobTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.directory = Path(tmp.name)
        self.root = self.directory / "forecasts"
        self.store = Mock()
        self.store.read.return_value = None

    def test_first_boot_and_recovery_preserve_pointers_and_verify_bytes(self):
        worker.restore(self.store, self.root)
        self.store.read.return_value = worker.pack(self.root)
        recovered = self.directory / "recovered"
        worker.restore(self.store, recovered)
        self.assertEqual((self.root / "index.json").read_bytes(), (recovered / "index.json").read_bytes())
        pointer = worker.read_json(recovered / "latest/forecast.wind.gfs.json")
        with (recovered / pointer["manifest_path"]).open("ab") as manifest:
            manifest.write(b" ")
        with self.assertRaisesRegex(ValueError, "SHA-256"):
            worker.pack(recovered)

    def test_unsafe_or_incomplete_archive_never_falls_back_to_old_baseline(self):
        data = io.BytesIO()
        with zipfile.ZipFile(data, "w") as archive:
            archive.writestr("../unexpected.json", "{}")
        self.store.read.return_value = data.getvalue()
        with self.assertRaisesRegex(ValueError, "Unsafe"):
            worker.restore(self.store, self.root)
        self.assertFalse((self.directory / "unexpected.json").exists())
        shutil.copytree(worker.BASE, self.root)
        index = worker.read_json(self.root / "index.json")
        del index["datasets"]["forecast.waves.gfswave"]
        (self.root / "index.json").write_text(json.dumps(index))
        with self.assertRaises(ValueError):
            worker.pack(self.root)

    def test_unchanged_model_avoids_grib_download_and_write(self):
        old = datetime(2026, 12, 14, 18, tzinfo=timezone.utc)
        with patch.object(worker, "available_cycles", return_value={"gfs": lambda: old}), \
                patch.object(worker.subprocess, "run") as command:
            worker.run("forecast-refresh", self.store, self.directory)
        command.assert_not_called()
        self.store.write.assert_not_called()

    def test_failed_pressure_update_does_not_commit_wind(self):
        def fail_after_wind(args, **kwargs):
            (Path(args[-1]) / "latest/forecast.wind.gfs.json").write_text("{}")
            raise subprocess.CalledProcessError(1, args)

        lookup = {"gfs": lambda: datetime(2026, 12, 15, tzinfo=timezone.utc)}
        with patch.object(worker, "available_cycles", return_value=lookup), \
                patch.object(worker.subprocess, "run", side_effect=fail_after_wind), \
                self.assertRaisesRegex(RuntimeError, "providers failed"):
            worker.run("forecast-refresh", self.store, self.directory)
        self.store.write.assert_not_called()
        path = "latest/forecast.wind.gfs.json"
        self.assertEqual((self.root / path).read_bytes(), (worker.BASE / path).read_bytes())

    def test_prior_monitor_snapshot_is_used_and_health_reports_have_distinct_keys(self):
        prior = Path("browser/data/operational-health.json").read_bytes()
        self.store.read.side_effect = {worker.MONITOR: prior}.get

        def check_report(**args):
            self.assertEqual(args["output_path"].read_bytes(), prior)
            return json.loads(prior)

        with patch.object(worker, "run_operational_monitor", side_effect=check_report):
            worker.run("forecast-monitor", self.store, self.directory)
        self.store.write.assert_called_once_with(worker.MONITOR, prior)
        self.store.write.reset_mock()

        def check_sources(index, **kwargs):
            kwargs["output_path"].write_bytes(b"{}")
            return {"generated_at": "test", "summary": {}}

        with patch.object(worker, "run_health_checks", side_effect=check_sources) as check:
            worker.run("catalog-health", self.store, self.directory)
        self.assertEqual(check.call_args.kwargs["operational_health_path"].read_bytes(), prior)
        self.store.write.assert_called_once_with(worker.HEALTH, b"{}")

    def test_review_requires_an_actual_snapshot_and_an_unused_destination(self):
        self.store.etags = {worker.SNAPSHOT: None}
        with self.assertRaisesRegex(ValueError, "no forecast snapshot"):
            review.download(self.store, self.root)
        self.assertFalse(self.root.exists())
        with self.assertRaisesRegex(ValueError, "new directory"):
            review.download(self.store, self.directory)

    def test_bucket_update_is_conditional_and_corruption_is_rejected(self):
        store = worker.Candidates.__new__(worker.Candidates)
        store.client, store.bucket, store.etags = Mock(), "test", {}
        data = b"report"
        response = dict(ETag="version", Metadata={"sha256": hashlib.sha256(data).hexdigest()})
        store.client.get_object.return_value = dict(response, Body=io.BytesIO(data))
        self.assertEqual(store.read(worker.HEALTH), data)
        store.write(worker.HEALTH, b"next")
        self.assertEqual(store.client.put_object.call_args.kwargs["IfMatch"], "version")
        store.client.get_object.return_value = dict(response, Body=io.BytesIO(b"bad"))
        with self.assertRaisesRegex(ValueError, "Digest mismatch"):
            store.read(worker.HEALTH)
