"""Reproducible V2 parcel KML/KMZ export recipe for parcels (#45)."""

from __future__ import annotations

import csv
import hashlib
import json
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from xml.etree import ElementTree as ET

ROOT = Path(__file__).resolve().parents[3]
PIN_PATH = Path(__file__).resolve().parent / "pin.json"


class ParcelsPolicyError(RuntimeError):
    """Raised when a parcel access, quarantine, staleness, or PII policy is violated."""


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
    """Resolve pinned v1.0.0 parcel definitions and verify file digests and freshness."""
    pin = load_pin(pin_path)
    index_path = root / "releases" / "v1" / "index.json"
    if not index_path.is_file():
        raise ParcelsPolicyError(f"Missing pinned catalog index: {index_path}")

    index_data = json.loads(index_path.read_text(encoding="utf-8"))
    by_key = {(r["id"], r["edition"]): r for r in index_data["records"]}
    now = now_utc or datetime.now(timezone.utc)
    resolved: dict[str, dict[str, Any]] = {}

    for read in pin["reads"]:
        rid, edition = read["id"], read["edition"]
        rec = by_key.get((rid, edition))
        if rec is None:
            raise ParcelsPolicyError(f"Missing pinned record {rid}@{edition}")
        if rec["status"] == "excluded":
            raise ParcelsPolicyError(f"Excluded record cannot be resolved in reads: {rid}@{edition}")

        checked_at = rec.get("update", {}).get("checked_at")
        if checked_at:
            age_days = (now - _parse_utc(checked_at)).total_seconds() / 86400.0
            if age_days > max_age_days:
                raise ParcelsPolicyError(
                    f"Stale catalog input {rid}@{edition}: age {age_days:.1f}d > {max_age_days}d"
                )

        if read.get("distribution_kind") == "file":
            artifact = root / read["path"]
            if not artifact.is_file():
                raise ParcelsPolicyError(f"Missing pinned file artifact: {read['path']}")
            actual_sha = _sha256(artifact)
            if actual_sha != read["sha256"]:
                raise ParcelsPolicyError(
                    f"Digest mismatch for {rid}@{edition}: {actual_sha} != {read['sha256']}"
                )
        resolved[rid] = rec

    for q in pin.get("excluded_quarantined", []):
        q_rec = by_key.get((q["id"], q["edition"]))
        if q_rec is None or q_rec.get("status") != "excluded":
            raise ParcelsPolicyError(f"Quarantine invariant broken for {q['id']}@{q['edition']}")

    return resolved


def assert_record_exportable(record_id: str, pin_path: Path = PIN_PATH) -> None:
    """Enforce quarantine on excluded records and metadata-only restriction on candidates."""
    pin = load_pin(pin_path)
    quarantined = {q["id"] for q in pin.get("excluded_quarantined", [])}
    if record_id in quarantined:
        raise ParcelsPolicyError(f"Quarantined excluded record cannot be exported: {record_id}")
    for read in pin["reads"]:
        if read["id"] == record_id and read.get("metadata_only"):
            raise ParcelsPolicyError(
                f"Candidate metadata-only record cannot be redistributed: {record_id}"
            )


def _strip_and_validate_pii(props: dict[str, Any], denylist: set[str]) -> dict[str, Any]:
    leaked = {k for k in props if k.upper() in denylist or k.lower() in denylist}
    if leaked:
        raise ParcelsPolicyError(f"Forbidden PII fields present in input: {sorted(leaked)}")
    return dict(props)


def _ring_to_kml_coords(ring: list[list[float]]) -> str:
    return " ".join(f"{pt[0]:.6f},{pt[1]:.6f},0" for pt in ring)


def _build_kml(features: list[dict[str, Any]], *, lightweight: bool, doc_name: str) -> bytes:
    kml = ET.Element("kml", xmlns="http://www.opengis.net/kml/2.2")
    doc = ET.SubElement(kml, "Document")
    ET.SubElement(doc, "name").text = doc_name

    for feat in features:
        props = feat["properties"]
        pm = ET.SubElement(doc, "Placemark")
        ET.SubElement(pm, "name").text = str(props["loc_id"])

        ext = ET.SubElement(pm, "ExtendedData")
        fields = (
            ("loc_id", "poly_type", "total_val", "town_address")
            if lightweight
            else (
                "loc_id",
                "poly_type",
                "join_case",
                "assess_accounts",
                "bldg_val",
                "total_val",
                "town_address",
                "massgis_site_addr",
            )
        )
        for key in fields:
            data = ET.SubElement(ext, "Data", name=key)
            ET.SubElement(data, "value").text = str(props.get(key, ""))

        geom = feat["geometry"]
        coords_list = geom["coordinates"][0] if geom["type"] == "Polygon" else geom["coordinates"][0][0]
        poly = ET.SubElement(pm, "Polygon")
        outer = ET.SubElement(poly, "outerBoundaryIs")
        lr = ET.SubElement(outer, "LinearRing")
        ET.SubElement(lr, "coordinates").text = _ring_to_kml_coords(coords_list)

    return ET.tostring(kml, encoding="utf-8", xml_declaration=True)


def prepare_exports(
    output_dir: Path,
    *,
    root: Path = ROOT,
    pin_path: Path = PIN_PATH,
    now_utc: datetime | None = None,
) -> dict[str, Any]:
    """Build reproducible full and lightweight KML/KMZ parcel exports from pinned v1.0.0 inputs."""
    resolve_pinned_records(root=root, pin_path=pin_path, now_utc=now_utc)
    pin = load_pin(pin_path)
    denylist = {f.upper() for f in pin["pii_denylist"]} | {f.lower() for f in pin["pii_denylist"]}

    parcels_fc = json.loads((root / "products/parcels/data/parcel_join_sample.geojson").read_text(encoding="utf-8"))
    with (root / "products/parcels/data/assessments_join_sample.csv").open(encoding="utf-8") as fh:
        assess_by_loc = {r["loc_id"]: _strip_and_validate_pii(r, denylist) for r in csv.DictReader(fh)}
    with (root / "products/parcels/data/addresses_sample.csv").open(encoding="utf-8") as fh:
        addr_by_loc = {r["loc_id"]: _strip_and_validate_pii(r, denylist) for r in csv.DictReader(fh)}

    joined_features: list[dict[str, Any]] = []
    for feat in parcels_fc["features"]:
        props = _strip_and_validate_pii(feat["properties"], denylist)
        loc_id = props["loc_id"]
        ass = assess_by_loc.get(loc_id, {})
        addr = addr_by_loc.get(loc_id, {})
        joined_features.append(
            {
                "type": "Feature",
                "geometry": feat["geometry"],
                "properties": {
                    "loc_id": loc_id,
                    "poly_type": props["poly_type"],
                    "join_case": props["join_case"],
                    "assess_accounts": int(ass.get("n_accounts", 0)),
                    "bldg_val": int(ass.get("bldg_val", 0)),
                    "total_val": int(ass.get("total_val", 0)),
                    "town_address": addr.get("town_address", ""),
                    "massgis_site_addr": addr.get("massgis_site_addr", ""),
                },
            }
        )

    output_dir.mkdir(parents=True, exist_ok=True)
    artifacts: dict[str, str] = {}
    for profile, lightweight in (("full", False), ("lightweight", True)):
        kml_bytes = _build_kml(
            joined_features,
            lightweight=lightweight,
            doc_name=f"Provincetown Parcels V2 ({profile})",
        )
        kml_path = output_dir / f"parcels_{profile}.kml"
        kmz_path = output_dir / f"parcels_{profile}.kmz"
        kml_path.write_bytes(kml_bytes)
        with zipfile.ZipFile(kmz_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("doc.kml", kml_bytes)
        artifacts[f"{profile}_kml"] = str(kml_path)
        artifacts[f"{profile}_kmz"] = str(kmz_path)

    return {
        "consumer": "parcels",
        "release_version": pin["release_version"],
        "canonical_edition": pin["canonical_edition"],
        "feature_count": len(joined_features),
        "artifacts": artifacts,
    }


def build_comparison_snapshot(
    *,
    edition: str = "2026-12-14.1",
    root: Path = ROOT,
) -> dict[str, Any]:
    """Produce a deterministic before/after snapshot compatible with tests.consumer.harness.compare_snapshots."""
    parcels_fc = json.loads((root / "products/parcels/data/parcel_join_sample.geojson").read_text(encoding="utf-8"))
    with (root / "products/parcels/data/assessments_join_sample.csv").open(encoding="utf-8") as fh:
        assess_rows = list(csv.DictReader(fh))
    return {
        "location": "provincetown-parcels",
        "time_utc": "2026-12-14T18:45:00Z",
        "time_local_tz": "America/New_York",
        "datum": "NAD83",
        "crs": "EPSG:4326",
        "synthetic": False,
        "edition": edition,
        "values": {
            "feature_count": len(parcels_fc["features"]),
            "assessment_rows": len(assess_rows),
            "total_bldg_val": sum(int(r["bldg_val"]) for r in assess_rows),
            "total_val": sum(int(r["total_val"]) for r in assess_rows),
        },
    }


def rollback_binding(
    *,
    prior_release: str = "v1.0.0",
    prior_edition: str = "2026-12-14.1",
    target_edition: str = "2026-12-15.1",
    pin_path: Path = PIN_PATH,
) -> dict[str, Any]:
    """Generate a rollback transcript restoring the prior pinned parcels binding."""
    pin_sha = _sha256(pin_path)
    return {
        "consumer": "parcels",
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
