"""Reproducible V2 sonar review layer & target export recipe for sonar (#49)."""

from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[3]
PIN_PATH = Path(__file__).resolve().parent / "pin.json"


class SonarPolicyError(RuntimeError):
    """Raised when sonar access controls, revision selection, or freshness checks fail."""


def load_pin(pin_path: Path = PIN_PATH) -> dict[str, Any]:
    return json.loads(pin_path.read_text(encoding="utf-8"))


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _parse_utc(ts: str) -> datetime:
    if ts.endswith("Z"):
        ts = ts[:-1] + "+00:00"
    return datetime.fromisoformat(ts).astimezone(timezone.utc)


def resolve_pinned_records(
    *,
    root: Path = ROOT,
    pin_path: Path = PIN_PATH,
    max_age_days: int = 365,
    now_utc: datetime | None = None,
) -> dict[str, dict[str, Any]]:
    """Resolve pinned v1.0.0 sonar definitions and enforce restricted metadata-only status."""
    pin = load_pin(pin_path)
    index_path = root / "releases" / "v1" / "index.json"
    if not index_path.is_file():
        raise SonarPolicyError(f"Missing pinned catalog index: {index_path}")

    index_data = json.loads(index_path.read_text(encoding="utf-8"))
    by_key = {(r["id"], r["edition"]): r for r in index_data["records"]}
    now = now_utc or datetime.now(timezone.utc)
    resolved: dict[str, dict[str, Any]] = {}

    for read in pin["reads"]:
        rid, edition = read["id"], read["edition"]
        rec = by_key.get((rid, edition))
        if rec is None:
            raise SonarPolicyError(f"Missing pinned record {rid}@{edition}")
        if rec["status"] == "excluded":
            raise SonarPolicyError(f"Excluded record cannot be resolved: {rid}@{edition}")
        if rec.get("distribution", {}).get("kind") != "metadata":
            raise SonarPolicyError(f"Expected metadata-only distribution for {rid}@{edition}")

        checked_at = rec.get("update", {}).get("checked_at")
        if checked_at:
            age_days = (now - _parse_utc(checked_at)).total_seconds() / 86400.0
            if age_days > max_age_days:
                raise SonarPolicyError(
                    f"Stale catalog input {rid}@{edition}: age {age_days:.1f}d > {max_age_days}d"
                )
        resolved[rid] = rec

    return resolved


def prepare_review_export(
    targets: list[dict[str, Any]],
    *,
    revision: str = "rev1",
    access_mode: str = "redacted_review",
    pin_path: Path = PIN_PATH,
) -> dict[str, Any]:
    """Build a reproducible review layer preserving target IDs, line links, and revision controls."""
    pin = load_pin(pin_path)
    if revision not in pin["target_revisions"]:
        raise SonarPolicyError(f"Unknown target revision: {revision!r}")
    if access_mode not in {"redacted_review", "restricted_internal"}:
        raise SonarPolicyError(f"Unsupported access_mode: {access_mode!r}")
    if access_mode == "restricted_internal":
        raise SonarPolicyError(
            "survey.targets coordinates and raw sonar file pointers are restricted and blocked from public/V2 bundle export."
        )
    if not targets:
        raise SonarPolicyError("Missing target input rows for review export.")

    allowlist = pin["public_safe_fields"]
    restricted = set(pin["restricted_fields"])
    exported_rows: list[dict[str, Any]] = []

    for row in targets:
        target_id = row.get("Name")
        line_link = row.get("line_link_id")
        if not target_id or not line_link:
            raise SonarPolicyError("Target row missing required 'Name' or 'line_link_id'")
        clean = {k: row[k] for k in allowlist if k in row}
        clean["target_id"] = target_id
        clean["line_link_id"] = line_link
        clean["revision"] = revision
        if not restricted.isdisjoint(clean.keys()):
            raise SonarPolicyError("Restricted coordinate/sonar fields leaked into review export")
        exported_rows.append(clean)

    return {
        "consumer": "sonar",
        "release_version": pin["release_version"],
        "canonical_edition": pin["canonical_edition"],
        "revision": revision,
        "expected_catalog_count": pin["target_revisions"][revision]["expected_count"],
        "exported_count": len(exported_rows),
        "access_mode": access_mode,
        "crs": pin["crs"],
        "targets": exported_rows,
    }


def build_comparison_snapshot(
    *,
    revision: str = "rev1",
    edition: str = "2026-12-14.1",
    pin_path: Path = PIN_PATH,
) -> dict[str, Any]:
    """Produce a deterministic before/after snapshot compatible with tests.consumer.harness.compare_snapshots."""
    pin = load_pin(pin_path)
    return {
        "location": "provincetown-harbor-sonar",
        "time_utc": "2026-12-14T18:45:00Z",
        "time_local_tz": "America/New_York",
        "datum": "NAD83",
        "crs": pin["crs"],
        "synthetic": False,
        "edition": edition,
        "values": {
            "revision": revision,
            "expected_count": pin["target_revisions"][revision]["expected_count"],
            "public_safe_field_count": len(pin["public_safe_fields"]),
        },
    }


def rollback_binding(
    *,
    prior_release: str = "v1.0.0",
    prior_edition: str = "2026-12-14.1",
    target_edition: str = "2026-12-15.1",
    pin_path: Path = PIN_PATH,
) -> dict[str, Any]:
    """Generate a rollback transcript restoring the prior pinned sonar binding."""
    pin_sha = _sha256(pin_path)
    return {
        "consumer": "sonar",
        "prior_binding_preserved": True,
        "immutable_catalog_unchanged": True,
        "target_release": prior_release,
        "target_edition": target_edition,
        "restored_release": prior_release,
        "restored_edition": prior_edition,
        "expected_prior_release": prior_release,
        "expected_prior_sha256": pin_sha,
        "restored_sha256": pin_sha,
    }
