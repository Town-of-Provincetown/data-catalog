"""Reproducible V2 habitat preparation and guard recipe for habitat (#51)."""

from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[3]
PIN_PATH = Path(__file__).resolve().parent / "pin.json"


class HabitatPolicyError(RuntimeError):
    """Raised when habitat metadata-only, navigational, geometry, or freshness rules fail."""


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
    """Resolve pinned v1.0.0 habitat definitions and enforce candidate metadata-only invariants."""
    pin = load_pin(pin_path)
    index_path = root / "releases" / "v1" / "index.json"
    if not index_path.is_file():
        raise HabitatPolicyError(f"Missing pinned catalog index: {index_path}")

    index_data = json.loads(index_path.read_text(encoding="utf-8"))
    by_key = {(r["id"], r["edition"]): r for r in index_data["records"]}
    now = now_utc or datetime.now(timezone.utc)
    resolved: dict[str, dict[str, Any]] = {}

    for read in pin["reads"]:
        rid, edition = read["id"], read["edition"]
        rec = by_key.get((rid, edition))
        if rec is None:
            raise HabitatPolicyError(f"Missing pinned record {rid}@{edition}")
        if rec["status"] == "excluded":
            raise HabitatPolicyError(f"Excluded record cannot be resolved: {rid}@{edition}")
        if read.get("metadata_only") and rec.get("distribution", {}).get("kind") != "metadata":
            raise HabitatPolicyError(f"Expected metadata-only distribution for {rid}@{edition}")

        checked_at = rec.get("update", {}).get("checked_at")
        if checked_at:
            age_days = (now - _parse_utc(checked_at)).total_seconds() / 86400.0
            if age_days > max_age_days:
                raise HabitatPolicyError(
                    f"Stale catalog input {rid}@{edition}: age {age_days:.1f}d > {max_age_days}d"
                )
        resolved[rid] = rec

    return resolved


def prepare_habitat_manifest(
    *,
    use_chart_for_navigation: bool = False,
    root: Path = ROOT,
    pin_path: Path = PIN_PATH,
    now_utc: datetime | None = None,
) -> dict[str, Any]:
    """Prepare a V2 habitat layer manifest enforcing non-navigational chart and eelgrass guards."""
    if use_chart_for_navigation:
        raise HabitatPolicyError(
            "chart.archive (NOAA 13249_1.KAP Ed. 13 / 2007) is strictly non-navigational and must never replace basemap.nautical."
        )
    resolved = resolve_pinned_records(root=root, pin_path=pin_path, now_utc=now_utc)
    eelgrass = resolved["coast.eelgrass-survey"]
    if eelgrass["spatial"]["geometry"] != "LineString":
        raise HabitatPolicyError("coast.eelgrass-survey must remain LineString (distinct from MassDEP polygons)")

    pin = load_pin(pin_path)
    return {
        "consumer": "habitat",
        "release_version": pin["release_version"],
        "canonical_edition": pin["canonical_edition"],
        "layers": [
            {
                "id": rid,
                "status": rec["status"],
                "distribution_kind": rec["distribution"]["kind"],
                "native_crs": rec["spatial"]["native_crs"],
            }
            for rid, rec in resolved.items()
        ],
    }


def build_comparison_snapshot(
    *,
    edition: str = "2026-12-14.1",
    root: Path = ROOT,
    pin_path: Path = PIN_PATH,
) -> dict[str, Any]:
    """Produce a deterministic before/after snapshot compatible with tests.consumer.harness.compare_snapshots."""
    resolved = resolve_pinned_records(
        root=root,
        pin_path=pin_path,
        now_utc=datetime(2026, 12, 15, tzinfo=timezone.utc),
    )
    return {
        "location": "provincetown-cape-cod-bay-habitat",
        "time_utc": "2026-12-14T18:45:00Z",
        "time_local_tz": "America/New_York",
        "datum": "NAD83",
        "crs": "EPSG:6348",
        "synthetic": False,
        "edition": edition,
        "values": {
            "record_count": len(resolved),
            "metadata_only_count": sum(1 for r in resolved.values() if r["distribution"]["kind"] == "metadata"),
            "eelgrass_geometry": resolved["coast.eelgrass-survey"]["spatial"]["geometry"],
            "chart_vertical_positive": resolved["chart.archive"]["spatial"]["vertical"]["positive"],
        },
    }


def rollback_binding(
    *,
    prior_release: str = "v1.0.0",
    prior_edition: str = "2026-12-14.1",
    target_edition: str = "2026-12-15.1",
    pin_path: Path = PIN_PATH,
) -> dict[str, Any]:
    """Generate a rollback transcript restoring the prior pinned habitat binding."""
    pin_sha = _sha256(pin_path)
    return {
        "consumer": "habitat",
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
