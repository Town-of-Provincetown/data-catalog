"""Tests for immutable V4 catalog supplements, isolation, rollback, and rejections (#140)."""

from __future__ import annotations

import hashlib
import json
import shutil
import tempfile
import unittest
from pathlib import Path

from scripts.catalog.data import ROOT, load
from scripts.catalog.supplement import build_frozen_subset, resolve_supplements


def _write_json(path: Path, obj: object) -> str:
    path.parent.mkdir(parents=True, exist_ok=True)
    raw = (json.dumps(obj, indent=2, sort_keys=True) + "\n").encode("utf-8")
    path.write_bytes(raw)
    return hashlib.sha256(raw).hexdigest()


def _make_service_record(
    *,
    rec_id: str,
    edition: str,
    owner: str,
    status: str = "approved",
    parents: list[dict[str, str]] | None = None,
    url: str = "https://observations.town-of-provincetown.example.gov/v1/environment/stations/example",
    citation: str = "Verified station service",
) -> dict:
    dist = (
        {"kind": "metadata", "reason": "Pending steward review"}
        if status != "approved"
        else {
            "kind": "service",
            "url": url,
            "request": "GET /v1/environment/stations/example",
            "response_mapping": "observed_at -> UTC Z",
            "max_age_seconds": 1200,
        }
    )
    return {
        "schema_version": 1,
        "id": rec_id,
        "edition": edition,
        "title": f"Test record {rec_id}",
        "owner": owner,
        "steward": "Town of Provincetown Harbormaster",
        "provider": "Town of Provincetown",
        "source_key": rec_id,
        "citation": citation,
        "vintage": "2026-12-15",
        "retrieved_at": "2026-12-15T05:00:00Z",
        "role": "service",
        "synthetic": False,
        "consumers": [owner],
        "parents": parents or [],
        "supersedes": None,
        "status": status,
        "transformation": "Direct pass-through",
        "quality": "Verified fixture",
        "rights": {
            "access": "public",
            "license": "U.S. Government public domain (17 U.S.C. 105)",
            "evidence": "Fixture policy test",
            "attribution": "Town of Provincetown",
            "redistribution": "permitted" if status == "approved" else "unknown",
            "cache": "1200s",
            "fields": ["observed_at", "value"],
            "review": "approved" if status == "approved" else "pending",
        },
        "spatial": "non-spatial",
        "time": {"meaning": "observation", "basis": "UTC Z"},
        "distribution": dist,
        "update": {
            "cadence": "600s",
            "checked_at": "2026-12-15T05:00:00Z",
            "on_failure": "Mark unavailable",
        },
    }


class CatalogSupplementTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)

        # Copy frozen V1 base artifacts and inventory manifests into isolated root
        shutil.copytree(ROOT / "releases" / "v1", self.root / "releases" / "v1")
        shutil.copytree(ROOT / "inventory", self.root / "inventory")
        shutil.copytree(ROOT / "products", self.root / "products")

        self.base_index = self.root / "releases" / "v1" / "index.json"
        self.base_sha = hashlib.sha256(self.base_index.read_bytes()).hexdigest()

        # Add unreferenced draft working record to prove working index is NOT promoted by default
        _write_json(
            self.root / "products" / "water" / "records" / "water.unselected-draft" / "2026-12-15.1.json",
            _make_service_record(
                rec_id="water.unselected-draft",
                edition="2026-12-15.1",
                owner="water",
                status="candidate",
            ),
        )

        # Prepare USGS and WeatherLink candidate supplement records
        self.usgs_rec = _make_service_record(
            rec_id="water.observed-usgs-test",
            edition="2026-12-15.1",
            owner="water",
            status="approved",
        )
        self.usgs_rec_sha = _write_json(
            self.root / "products" / "water" / "records" / "water.observed-usgs-test" / "2026-12-15.1.json",
            self.usgs_rec,
        )
        self.wl_rec = _make_service_record(
            rec_id="weather.observed-harbor-test",
            edition="2026-12-15.1",
            owner="weather",
            status="candidate",
        )
        self.wl_rec_sha = _write_json(
            self.root / "products" / "weather" / "records" / "weather.observed-harbor-test" / "2026-12-15.1.json",
            self.wl_rec,
        )

        self.usgs_sup = self.root / "releases" / "supplements" / "usgs.json"
        self.usgs_sup_sha = _write_json(
            self.usgs_sup,
            {
                "schema_version": 1,
                "supplement_id": "v4-usgs-test",
                "edition": "2026-12-15.1",
                "base_release": "v1.0.0",
                "base_index_path": "releases/v1/index.json",
                "base_index_sha256": self.base_sha,
                "previous_version": None,
                "publisher_revision": 1,
                "reviewed_by": "Town of Provincetown Harbormaster",
                "status": "approved",
                "selected_records": [
                    {
                        "id": "water.observed-usgs-test",
                        "edition": "2026-12-15.1",
                        "owner": "water",
                        "status": "approved",
                        "sha256": self.usgs_rec_sha,
                    }
                ],
            },
        )

        self.wl_sup = self.root / "releases" / "supplements" / "wl.json"
        self.wl_sup_sha = _write_json(
            self.wl_sup,
            {
                "schema_version": 1,
                "supplement_id": "v4-weatherlink-test",
                "edition": "2026-12-15.1",
                "base_release": "v1.0.0",
                "base_index_path": "releases/v1/index.json",
                "base_index_sha256": self.base_sha,
                "previous_version": None,
                "publisher_revision": 2,
                "reviewed_by": "Town of Provincetown Harbormaster",
                "status": "approved",
                "selected_records": [
                    {
                        "id": "weather.observed-harbor-test",
                        "edition": "2026-12-15.1",
                        "owner": "weather",
                        "status": "candidate",
                        "sha256": self.wl_rec_sha,
                    }
                ],
            },
        )

    def test_add_either_combine_and_rollback_without_mutating_v1(self) -> None:
        v1_before = (ROOT / "releases" / "v1" / "index.json").read_bytes()
        frozen_out = build_frozen_subset(ROOT / "releases" / "v1" / "index.json", ROOT)
        self.assertEqual(frozen_out["index.json"].encode("utf-8"), v1_before)

        # 1. USGS only
        out_usgs = resolve_supplements([self.usgs_sup], base_index_path=self.base_index, working_root=self.root)
        ids_usgs = {r["id"] for r in out_usgs["records"]}
        self.assertEqual(len(out_usgs["records"]), 81)
        self.assertIn("water.observed-usgs-test", ids_usgs)
        self.assertNotIn("weather.observed-harbor-test", ids_usgs)
        self.assertNotIn("water.unselected-draft", ids_usgs)

        # 2. WeatherLink only
        out_wl = resolve_supplements([self.wl_sup], base_index_path=self.base_index, working_root=self.root)
        self.assertEqual(len(out_wl["records"]), 81)
        self.assertIn("weather.observed-harbor-test", {r["id"] for r in out_wl["records"]})

        # 3. Combined USGS + WeatherLink written atomically
        resolved_path = self.root / "out" / "resolved.json"
        out_both = resolve_supplements(
            [self.usgs_sup, self.wl_sup],
            base_index_path=self.base_index,
            working_root=self.root,
            out_path=resolved_path,
        )
        self.assertEqual(len(out_both["records"]), 82)
        self.assertTrue(resolved_path.is_file())

        # 4. Roll back WeatherLink supplement -> returns cleanly to USGS-only 81 records
        out_rb = resolve_supplements(
            [self.usgs_sup],
            base_index_path=self.base_index,
            working_root=self.root,
            out_path=resolved_path,
        )
        self.assertEqual(len(out_rb["records"]), 81)
        self.assertEqual(sum(len(d["reads"]) for d in out_rb["dependencies"].values()), 137)

    def test_rejections_stale_publisher_hashes_parents_and_partial_writes(self) -> None:
        # Stale publisher revision rejected
        with self.assertRaisesRegex(ValueError, "Stale publisher_revision"):
            resolve_supplements(
                [self.usgs_sup],
                base_index_path=self.base_index,
                working_root=self.root,
                min_publisher_revision=5,
            )

        # Draft supplement rejected unless allow_draft=True
        draft_sup = self.root / "releases" / "supplements" / "draft.json"
        _write_json(
            draft_sup,
            {**load(self.usgs_sup), "status": "draft", "publisher_revision": 3},
        )
        with self.assertRaisesRegex(ValueError, "Draft supplement"):
            resolve_supplements([draft_sup], base_index_path=self.base_index, working_root=self.root)

        # Bad SHA-256 rejected and target file stays untouched
        target = self.root / "out" / "atomic.json"
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("KEEP_PRIOR\n", encoding="utf-8")
        bad_hash = self.root / "releases" / "supplements" / "badhash.json"
        bad_obj = load(self.usgs_sup)
        bad_obj["selected_records"][0]["sha256"] = "0" * 64
        _write_json(bad_hash, bad_obj)
        with self.assertRaisesRegex(ValueError, "Invalid SHA-256"):
            resolve_supplements(
                [bad_hash],
                base_index_path=self.base_index,
                working_root=self.root,
                out_path=target,
            )
        self.assertEqual(target.read_text(encoding="utf-8"), "KEEP_PRIOR\n")

        # Duplicate / conflicting edition across supplements rejected
        dup_sup = self.root / "releases" / "supplements" / "dup.json"
        _write_json(dup_sup, {**load(self.usgs_sup), "publisher_revision": 2})
        with self.assertRaisesRegex(ValueError, "Conflicting edition"):
            resolve_supplements(
                [self.usgs_sup, dup_sup],
                base_index_path=self.base_index,
                working_root=self.root,
            )

        # Unapproved parent on approved record rejected
        bad_child = _make_service_record(
            rec_id="weather.approved-bad-child",
            edition="2026-12-15.1",
            owner="weather",
            status="approved",
            parents=[{"id": "weather.observed-harbor-test", "edition": "2026-12-15.1"}],
        )
        child_sha = _write_json(
            self.root / "products" / "weather" / "records" / "weather.approved-bad-child" / "2026-12-15.1.json",
            bad_child,
        )
        bad_parent_sup = self.root / "releases" / "supplements" / "badparent.json"
        _write_json(
            bad_parent_sup,
            {
                **load(self.wl_sup),
                "publisher_revision": 4,
                "selected_records": [
                    *load(self.wl_sup)["selected_records"],
                    {
                        "id": "weather.approved-bad-child",
                        "edition": "2026-12-15.1",
                        "owner": "weather",
                        "status": "approved",
                        "sha256": child_sha,
                    },
                ],
            },
        )
        with self.assertRaisesRegex(ValueError, "unapproved parent"):
            resolve_supplements([bad_parent_sup], base_index_path=self.base_index, working_root=self.root)


if __name__ == "__main__":
    unittest.main()
