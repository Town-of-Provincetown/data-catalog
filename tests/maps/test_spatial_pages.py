"""Rehearse spatial capture and recovery without any public requests."""
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from forecast.snapshot import read, restore
from forecast.spatial.pages import FORECAST, SPATIAL, LEGACY_REVISION, assemble, attach, capture, check, retain
from forecast.spatial.rolling import encode, parse_utc
from scripts import pages_snapshot

ROOT = Path(__file__).resolve().parents[2]
NOW = parse_utc("2026-12-15T02:00:00Z")


class SpatialPagesTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.first = self.base / "first"
        assemble(ROOT / "browser", self.first, now=NOW)
        self.current = self.base / "current"
        # Re-serialize the index to change identity without inventing a provider run.
        source = self.base / "source"
        shutil.copytree(ROOT / "browser", source)
        index = source / FORECAST / "index.json"
        index.write_bytes(encode(read(index)))
        (source / "staging").mkdir()
        (source / "staging/index.html").write_text("previous preview")
        assemble(source, self.current, prior=self.first, now=NOW)
        self.assertFalse((self.current / "staging").exists())
        (self.current / "revision.txt").write_text("a" * 40)
        (self.current / "publication.txt").write_text("test-release")
        (self.current / "data/observations.json").write_text("{}")
        self.latest = read(self.current / SPATIAL / "latest.json")
        self.out = self.base / "capture"

    def fetch(self, path, **kwargs):
        return (self.current / path).read_bytes()

    def test_preserve_through_capture_code_release_and_restore(self):
        with patch.object(pages_snapshot, "fetch", self.fetch):
            capture(self.out)
        self.assertEqual(self.latest["previous_sha256"], read(self.first / SPATIAL / "latest.json")["sha256"])
        self.assertEqual(pages_snapshot.digest(self.current), pages_snapshot.digest(self.out))
        self.assertEqual(len(pages_snapshot.files(self.out / SPATIAL)), 9)
        clean = self.base / "clean"
        shutil.copytree(ROOT / "browser", clean)
        restore(self.out / "data", clean / "data")
        self.assertFalse((clean / SPATIAL).exists())
        orphan = clean / FORECAST / "orphan.json"
        orphan.write_text("{}")
        with self.assertRaisesRegex(ValueError, "unreferenced"):
            assemble(clean, self.base / "bad", prior=self.out, now=NOW)
        self.assertFalse((self.base / "bad").exists())
        orphan.unlink()
        (clean / "index.html").write_text("new site")
        code = self.base / "code"
        assemble(clean, code, prior=self.out, now=parse_utc("2026-12-20T00:00:00Z"))
        self.assertEqual(pages_snapshot.digest(code / SPATIAL), pages_snapshot.digest(self.out / SPATIAL))
        self.assertEqual((code / "index.html").read_text(), "new site")
        with patch.object(pages_snapshot, "fetch", self.fetch):
            with self.assertRaises(ValueError):
                pages_snapshot.verify(code, retries=1)
            pages_snapshot.verify(self.out, retries=1)

    def test_reject_tampered_previous_pack_and_pointer_race(self):
        previous = self.latest["previous_sha256"]
        for bad_path in [f"editions/{previous}/weather-mslp.json", "latest.json"]:
            calls = 0

            def tamper(path, **kwargs):
                nonlocal calls
                if path == f"{SPATIAL}/{bad_path}":
                    calls += 1
                    if bad_path != "latest.json" or calls > 1:
                        return b"changed"
                return self.fetch(path)

            with patch.object(pages_snapshot, "fetch", tamper), self.assertRaises(ValueError):
                capture(self.out)
            self.assertFalse(self.out.exists())

    def test_reject_crossed_index_and_unsafe_digest(self):
        for key in ("sha256", "previous_sha256"):
            pointer = self.latest.copy()
            pointer[key] = self.latest["previous_sha256"] if key == "sha256" else "../x"
            if key == "sha256":
                pointer["previous_sha256"] = None
            (self.current / SPATIAL / "latest.json").write_bytes(encode(pointer))
            with patch.object(pages_snapshot, "fetch", self.fetch), self.assertRaises(ValueError):
                capture(self.out)
            self.assertFalse(self.out.exists())

    def test_bootstrap_and_require_subsequent_capture(self):
        prior = self.base / "legacy"
        prior.mkdir()
        revision = prior / "revision.txt"
        revision.write_text(LEGACY_REVISION + "\n")
        retain(prior)
        shutil.copytree(ROOT / "browser", self.out)
        attach(self.out, prior, now=NOW)
        check(self.out, prior)
        self.assertEqual(read(self.first / SPATIAL / "latest.json"), read(self.out / SPATIAL / "latest.json"))
        revision.write_text("b" * 40)
        with self.assertRaises(FileNotFoundError):
            retain(prior)

    def test_advance_and_reject_dropped_rollback(self):
        (self.first / "revision.txt").write_text("b" * 40)
        shutil.copytree(self.base / "source", self.out)
        attach(self.out, self.first, now=NOW)
        check(self.out, self.first)
        self.assertEqual(read(self.out / SPATIAL / "latest.json"), self.latest)
        (self.out / SPATIAL / "latest.json").write_bytes(encode(dict(self.latest, previous_sha256=None)))
        shutil.rmtree(self.out / SPATIAL / "editions" / self.latest["previous_sha256"])
        with self.assertRaisesRegex(ValueError, "rollback"):
            check(self.out, self.first)
