"""Immutable V4 catalog supplement manifest validation and deterministic index resolution (#140)."""

from __future__ import annotations

import hashlib
import json
import os
import tempfile
from dataclasses import replace
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator, FormatChecker

from .checks import MAX_BYTES, PRIVATE, check_fields, geospatial, integrity, publication
from .data import ROOT, Catalog, identity, load, require, validate, validator

SUPPLEMENT_SCHEMA: dict[str, Any] = {
    "$schema": "https://json-schema.org/draft/2020-12/schema",
    "title": "Catalog Supplement Manifest v1",
    "type": "object",
    "additionalProperties": False,
    "required": [
        "schema_version",
        "supplement_id",
        "edition",
        "base_release",
        "base_index_path",
        "base_index_sha256",
        "previous_version",
        "publisher_revision",
        "reviewed_by",
        "status",
        "selected_records",
    ],
    "properties": {
        "schema_version": {"const": 1},
        "supplement_id": {"type": "string", "pattern": "^[a-z][a-z0-9]*(?:-[a-z0-9]+)*$"},
        "edition": {"type": "string", "pattern": "^[a-z0-9]+(?:[.-][a-z0-9]+)*$"},
        "base_release": {"type": "string", "minLength": 1},
        "base_index_path": {"type": "string", "minLength": 1},
        "base_index_sha256": {"type": "string", "pattern": "^[0-9a-f]{64}$"},
        "previous_version": {
            "oneOf": [
                {"type": "null"},
                {
                    "type": "object",
                    "additionalProperties": False,
                    "required": ["supplement_id", "edition", "sha256"],
                    "properties": {
                        "supplement_id": {"type": "string", "minLength": 1},
                        "edition": {"type": "string", "minLength": 1},
                        "sha256": {"type": "string", "pattern": "^[0-9a-f]{64}$"},
                    },
                },
            ]
        },
        "publisher_revision": {"type": "integer", "minimum": 1},
        "reviewed_by": {"type": "string", "pattern": "\\S"},
        "status": {"enum": ["approved", "draft"]},
        "notes": {"type": "string"},
        "selected_records": {
            "type": "array",
            "minItems": 1,
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["id", "edition", "owner", "status", "sha256"],
                "properties": {
                    "id": {"type": "string", "pattern": "^[a-z][a-z0-9]*(?:[.-][a-z0-9]+)*$"},
                    "edition": {"type": "string", "pattern": "^[a-z0-9]+(?:[.-][a-z0-9]+)*$"},
                    "owner": {"type": "string", "pattern": "^[a-z][a-z0-9]*(?:-[a-z0-9]+)*$"},
                    "status": {"enum": ["approved", "candidate", "excluded"]},
                    "sha256": {"type": "string", "pattern": "^[0-9a-f]{64}$"},
                },
            },
        },
        "selected_manifests": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["consumer", "sha256"],
                "properties": {
                    "consumer": {"type": "string", "pattern": "^[a-z][a-z0-9]*(?:-[a-z0-9]+)*$"},
                    "sha256": {"type": "string", "pattern": "^[0-9a-f]{64}$"},
                },
            },
        },
    },
}

_SUPPLEMENT_VALIDATOR = Draft202012Validator(SUPPLEMENT_SCHEMA, format_checker=FormatChecker())


def _sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def load_supplement(path: Path) -> dict[str, Any]:
    data = load(path)
    validate(_SUPPLEMENT_VALIDATOR, data, path)
    return data


def _publication(selected: Catalog) -> None:
    """Check the selected records and every other edition in the checkout.

    The file scan covers the whole checkout. A selection that leaves out an edition
    must still recognise the file which that edition registers.
    """
    records = {identity(r): r for r in Catalog.read(selected.root).records}
    records.update({identity(r): r for r in selected.records})
    publication(replace(selected, records=list(records.values())))


def _catalog_from_frozen_base(base_index: dict[str, Any], working_root: Path) -> Catalog:
    records = sorted(base_index["records"], key=identity)
    manifests = dict(base_index.get("dependencies") or {})
    census = working_root / "inventory" / "coverage" / "keys.json"
    if census.is_file():
        expected = set(load(census))
    else:
        expected = set(manifests.keys())
    return Catalog(working_root, records, manifests, expected)


def build_frozen_subset(
    base_index_path: Path = ROOT / "releases" / "v1" / "index.json",
    working_root: Path = ROOT,
) -> dict[str, str]:
    """Deterministically rebuild the exact pinned V1 subset without including V3/V4 records."""
    base_index = load(base_index_path)
    pinned_keys = {identity(r) for r in base_index["records"]}
    full_catalog = Catalog.read(working_root)
    by_key = {identity(r): r for r in full_catalog.records}

    missing_pinned = sorted(pinned_keys - set(by_key.keys()))
    require(not missing_pinned, f"Missing pinned V1 editions in checkout: {missing_pinned}")

    frozen_records = sorted((by_key[k] for k in pinned_keys), key=identity)
    frozen_manifests = {
        k: full_catalog.manifests[k]
        for k in sorted((base_index.get("dependencies") or {}).keys())
        if k in full_catalog.manifests
    }
    require(
        len(frozen_manifests) == len(base_index.get("dependencies") or {}),
        "Missing pinned V1 consumer manifest in checkout",
    )
    frozen_catalog = Catalog(working_root, frozen_records, frozen_manifests, full_catalog.expected)
    integrity(frozen_catalog)
    geospatial(frozen_catalog)
    _publication(frozen_catalog)
    return frozen_catalog.outputs()


def resolve_supplements(
    supplement_paths: list[Path],
    *,
    base_index_path: Path = ROOT / "releases" / "v1" / "index.json",
    working_root: Path = ROOT,
    allow_draft: bool = False,
    min_publisher_revision: int = 1,
    prior_manifest_digests: dict[tuple[str, str], str] | None = None,
    out_path: Path | None = None,
) -> dict[str, Any]:
    """Validate and deterministically combine frozen base index + explicit supplements."""
    base_bytes = base_index_path.read_bytes()
    base_sha = hashlib.sha256(base_bytes).hexdigest()
    base_index = load(base_index_path)

    rec_validator = validator("record")
    dep_validator = validator("dependencies")

    base_records = [dict(r) for r in base_index["records"]]
    base_keys = {identity(r) for r in base_records}
    owners: dict[str, str] = {}
    for r in base_records:
        owners[r["id"]] = r["owner"]

    combined_records: list[dict[str, Any]] = list(base_records)
    combined_manifests: dict[str, Any] = dict(base_index.get("dependencies") or {})
    seen_supplement_keys: set[tuple[str, str]] = set()
    supplement_meta: list[dict[str, Any]] = []
    manifest_digests = dict(prior_manifest_digests or {})
    prev_rev = min_publisher_revision - 1

    for spath in supplement_paths:
        sup = load_supplement(spath)
        sup_sha = _sha256_file(spath)
        sup_key = (sup["supplement_id"], sup["edition"])

        require(
            allow_draft or sup["status"] == "approved",
            f"Draft supplement {sup_key} rejected in non-draft resolution",
        )
        require(
            sup["base_index_sha256"] == base_sha,
            f"Supplement {sup_key} base_index_sha256 mismatch",
        )
        require(
            sup["publisher_revision"] >= min_publisher_revision and sup["publisher_revision"] > prev_rev,
            f"Stale publisher_revision {sup['publisher_revision']} on {sup_key}",
        )
        prev_rev = sup["publisher_revision"]

        prev = sup["previous_version"]
        if prev is not None:
            pkey = (prev["supplement_id"], prev["edition"])
            if pkey in manifest_digests:
                require(
                    manifest_digests[pkey] == prev["sha256"],
                    f"Supplement {sup_key} previous_version hash mismatch for {pkey}",
                )
        manifest_digests[sup_key] = sup_sha

        local_keys: set[tuple[str, str]] = set()
        for entry in sup["selected_records"]:
            ekey = (entry["id"], entry["edition"])
            require(ekey not in local_keys, f"Duplicate edition {ekey} inside supplement {sup_key}")
            require(ekey not in base_keys, f"Conflicting edition {ekey} already in base release")
            require(
                ekey not in seen_supplement_keys,
                f"Conflicting edition {ekey} across supplements",
            )
            local_keys.add(ekey)
            seen_supplement_keys.add(ekey)

            rec_path = working_root / "products" / entry["owner"] / "records" / entry["id"] / f"{entry['edition']}.json"
            require(rec_path.is_file(), f"Partial publication rejected: missing record {rec_path}")
            require(_sha256_file(rec_path) == entry["sha256"], f"Invalid SHA-256 for {ekey}")
            raw_text = rec_path.read_text(encoding="utf-8")
            require(
                rec_path.stat().st_size <= MAX_BYTES and "\0" not in raw_text and not PRIVATE.search(raw_text),
                f"Unauthorized or private content detected in {rec_path.name}",
            )

            rec = load(rec_path)
            validate(rec_validator, rec, rec_path)
            require(identity(rec) == ekey, f"Record identity mismatch in {rec_path.name}")
            require(rec["owner"] == entry["owner"], f"Owner mismatch in {rec_path.name}")
            require(rec["status"] == entry["status"], f"Status mismatch for {ekey}: expected {entry['status']}")

            if rec["status"] in ("candidate", "excluded"):
                require(
                    rec["distribution"]["kind"] == "metadata",
                    f"Candidate/excluded record {ekey} must stay metadata-only",
                )
            else:
                require(
                    rec["distribution"]["kind"] != "metadata",
                    f"Approved record {ekey} cannot use metadata distribution",
                )
                if rec["distribution"]["kind"] == "file":
                    art = working_root / "products" / rec["owner"] / rec["distribution"]["path"]
                    require(art.is_file(), f"Missing artifact for {ekey}")
                    check_fields(art, rec["distribution"], set(rec["rights"]["fields"]))

            prev_owner = owners.setdefault(rec["id"], rec["owner"])
            require(prev_owner == rec["owner"], f"Conflicting owner for {rec['id']}")
            combined_records.append(rec)

        for m_entry in sup.get("selected_manifests") or []:
            cname = m_entry["consumer"]
            m_path = working_root / "inventory" / cname / "dependencies.json"
            require(m_path.is_file(), f"Missing manifest {m_path}")
            require(_sha256_file(m_path) == m_entry["sha256"], f"Invalid manifest SHA-256 for {cname}")
            m_obj = load(m_path)
            validate(dep_validator, m_obj, m_path)
            require(m_obj["consumer"] == cname, f"Manifest consumer mismatch for {cname}")
            combined_manifests[cname] = m_obj

        supplement_meta.append(
            {
                "supplement_id": sup["supplement_id"],
                "edition": sup["edition"],
                "publisher_revision": sup["publisher_revision"],
                "reviewed_by": sup["reviewed_by"],
                "status": sup["status"],
                "sha256": sup_sha,
                "record_count": len(sup["selected_records"]),
            }
        )

    census = working_root / "inventory" / "coverage" / "keys.json"
    expected_keys = set(load(census)) if census.is_file() else set(combined_manifests.keys())
    resolved_catalog = Catalog(
        working_root,
        sorted(combined_records, key=identity),
        combined_manifests,
        expected_keys,
    )
    integrity(resolved_catalog)
    geospatial(resolved_catalog)
    _publication(resolved_catalog)

    resolved_index = {
        "schema_version": 1,
        "base_release": base_index.get("release_version") or "v1.0.0",
        "base_index_sha256": base_sha,
        "supplements": supplement_meta,
        "records": resolved_catalog.records,
        "dependencies": resolved_catalog.manifests,
    }

    if out_path is not None:
        encoded = json.dumps(resolved_index, sort_keys=True, indent=2, allow_nan=False) + "\n"
        out_path.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=out_path.parent, delete=False
        ) as handle:
            handle.write(encoded)
            tmp_name = handle.name
        os.replace(tmp_name, out_path)

    return resolved_index
