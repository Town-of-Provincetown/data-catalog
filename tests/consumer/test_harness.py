"""Unit tests for tests.consumer.harness subcommands."""

from __future__ import annotations

import hashlib
import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tests.consumer.harness import (  # noqa: E402
    check_confidentiality,
    check_offline,
    check_rollback,
    check_stale_feed,
    check_unavailable_input,
    check_version,
    compare_snapshots,
    format_evidence,
)


class ConsumerHarnessTests(unittest.TestCase):
    def test_version_pass_and_fail(self) -> None:
        ok = check_version(
            {
                "consumer": "water",
                "release_version": "v1.0.0",
                "schema_version": 1,
                "reads": [
                    {
                        "id": "water.station-pvhm3",
                        "edition": "2026-12-14.1",
                        "sha256": "c97ef83574669a3895479dacd537199f0918ad90e51d61ec125afc7d74e5a863",
                    }
                ],
            }
        )
        self.assertTrue(ok["ok"], ok)

        bad_deferred = check_version(
            {
                "consumer": "mooring",
                "release_version": "v1.0.0",
                "schema_version": 1,
                "reads": [],
            }
        )
        self.assertFalse(bad_deferred["ok"])

        bad_excluded = check_version(
            {
                "consumer": "parcels",
                "release_version": "v1.0.0",
                "schema_version": 1,
                "reads": [{"id": "property.structures-2025", "edition": "2026-12-14.1"}],
            }
        )
        self.assertFalse(bad_excluded["ok"])

    def test_stale_feed_catches_http_200_stale_observation(self) -> None:
        fresh = check_stale_feed(
            {
                "record_id": "water.observed",
                "edition": "2026-12-14.1",
                "http_status": 200,
                "source_timestamp": "2026-12-14T18:24:00Z",
                "checked_at": "2026-12-14T18:30:00Z",
            }
        )
        self.assertTrue(fresh["ok"])
        self.assertEqual(fresh["status"], "fresh")

        stale = check_stale_feed(
            {
                "record_id": "water.observed",
                "edition": "2026-12-14.1",
                "http_status": 200,
                "source_timestamp": "2026-12-14T17:00:00Z",
                "checked_at": "2026-12-14T18:30:00Z",
            }
        )
        self.assertFalse(stale["ok"])
        self.assertEqual(stale["status"], "stale")

    def test_unavailable_input_rejects_silent_synthetic_fallback(self) -> None:
        ok = check_unavailable_input(
            {
                "fixture_kind": "http_error",
                "http_status": 503,
                "error_surfaced": True,
                "silent_synthetic_fallback": False,
                "stale_or_failed_marked_live": False,
            }
        )
        self.assertTrue(ok["ok"])

        bad = check_unavailable_input(
            {
                "fixture_kind": "timeout",
                "error_surfaced": False,
                "silent_synthetic_fallback": True,
            }
        )
        self.assertFalse(bad["ok"])
        self.assertEqual(len(bad["errors"]), 2)

    def test_confidentiality_detects_pii_and_internal_paths(self) -> None:
        with tempfile.TemporaryDirectory(dir="/private/tmp") as td:
            p = Path(td) / "sample.json"
            p.write_text(json.dumps({"parcel_id": "12-34", "assessed_total": 500000}), encoding="utf-8")
            self.assertTrue(check_confidentiality([p])["ok"])

            bad_p = Path(td) / "leak.json"
            bad_p.write_text(
                json.dumps({"licensee_name": "Jane Doe", "note": "/private/" + "var/tmp/secret.qgz"}),
                encoding="utf-8",
            )
            res = check_confidentiality([bad_p])
            self.assertFalse(res["ok"])
            self.assertGreaterEqual(len(res["errors"]), 2)

    def test_offline_bundle_validation(self) -> None:
        with tempfile.TemporaryDirectory(dir="/private/tmp") as td:
            root = Path(td)
            data = (ROOT / "products/wind/data/wind-field-sample.csv").read_bytes()
            sha = hashlib.sha256(data).hexdigest()
            art = root / "wind-field-sample.csv"
            art.write_bytes(data)

            ok = check_offline(
                {
                    "consumer": "wind",
                    "release_version": "v1.0.0",
                    "artifacts": [
                        {
                            "id": "demo.wind-field",
                            "edition": "2026-12-14.1",
                            "path": "wind-field-sample.csv",
                            "sha256": sha,
                            "synthetic_labeled": True,
                        }
                    ],
                },
                base_dir=root,
            )
            self.assertTrue(ok["ok"], ok)

            bad = check_offline(
                {
                    "consumer": "wind",
                    "release_version": "v1.0.0",
                    "runtime_urls": ["https://example.com/live"],
                    "artifacts": [
                        {
                            "id": "demo.wind-field",
                            "edition": "2026-12-14.1",
                            "path": "wind-field-sample.csv",
                            "sha256": sha,
                            "synthetic_labeled": False,
                        }
                    ],
                },
                base_dir=root,
            )
            self.assertFalse(bad["ok"])
            self.assertEqual(len(bad["errors"]), 2)

    def test_rollback_and_compare_and_evidence(self) -> None:
        rb = check_rollback(
            {
                "consumer": "water",
                "prior_binding_preserved": True,
                "immutable_catalog_unchanged": True,
                "target_release": "v1.1.0",
                "target_edition": "2027-01-01.1",
                "restored_release": "v1.0.0",
                "restored_edition": "2026-12-14.1",
                "expected_prior_release": "v1.0.0",
                "restored_sha256": "abc123",
                "expected_prior_sha256": "abc123",
            }
        )
        self.assertTrue(rb["ok"], rb)

        cmp_ok = compare_snapshots(
            {
                "location": "PVHM3",
                "time_utc": "2026-12-14T18:24:00Z",
                "time_local_tz": "America/New_York",
                "datum": "MLLW",
                "crs": "EPSG:4326",
                "synthetic": False,
                "values": {"primary_ft": 8.59},
            },
            {
                "location": "PVHM3",
                "time_utc": "2026-12-14T18:24:00Z",
                "time_local_tz": "America/New_York",
                "datum": "MLLW",
                "crs": "EPSG:4326",
                "synthetic": False,
                "values": {"primary_ft": 8.5900001},
            },
            tolerance=1e-5,
        )
        self.assertTrue(cmp_ok["ok"], cmp_ok)

        md = format_evidence(
            consumer="water",
            v2_issue="#39",
            pr_url="https://github.com/Town-of-Provincetown/tools/pull/1",
            environment="clean checkout",
            results=[rb, cmp_ok],
        )
        self.assertIn("V2 Migration Evidence", md)
        self.assertIn("**PASS**", md)


if __name__ == "__main__":
    unittest.main()
