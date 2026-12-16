"""Town CI/CD 3-condition verified automatic/operator rollback for V5 map editions."""

from __future__ import annotations

import hashlib
import re
import time
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from maps.manifest import ManifestLoadError, find_catalog_root, parse_json_strict
from maps.pipeline.errors import PipelineConfigError, PipelineRejectionError
from maps.pipeline.io import (
    assert_max_json_depth,
    build_current_pointer,
    ensure_safe_directory,
    hash_local_file_safe,
    is_pmtiles_asset,
    is_valid_strong_etag,
    local_pointer_lock,
    read_bytes_safe,
    read_current_pointer_local,
    read_current_pointer_s3,
    read_verification_record_local,
    read_verification_record_s3,
    reject_if_restricted_path,
    resolve_hosted_asset_storage_key,
    verify_pmtiles_v3_local_file,
    verify_pmtiles_v3_s3_object,
    write_current_pointer_local,
    write_current_pointer_s3,
)
from maps.pipeline.publish import check_pierkeeper_runtime_urls, validate_manifest_with_catalog
from maps.storage.errors import ObjectNotFoundError, StorageError
from maps.storage.keys import BucketZone, published_manifest_key, validate_edition
from maps.storage.sigv4 import sha256_hex
from maps.storage.store import ScopedObjectStore

_SHA256_RE = re.compile(r"\A[0-9a-f]{64}\Z", re.ASCII)


def _assert_passing_verification(
    record: Mapping[str, Any] | None,
    target_edition: str,
) -> None:
    """Enforce Town CI/CD Automatic Recovery Condition #1 (recorded passing verification)."""
    if record is None:
        raise PipelineRejectionError(
            f"Rollback refused (Town CI/CD Condition #1): target edition {target_edition!r} has no recorded passing verification",
            code="rollback_unverified_target",
            details={"target_edition": target_edition},
        )
    if record.get("passed") is not True:
        raise PipelineRejectionError(
            f"Rollback refused (Town CI/CD Condition #1): target edition {target_edition!r} verification did not pass",
            code="rollback_unverified_target",
            details={"target_edition": target_edition, "passed": record.get("passed")},
        )
    if record.get("edition") != target_edition:
        raise PipelineRejectionError(
            f"Rollback refused (Town CI/CD Condition #1): verification record edition does not match {target_edition!r}",
            code="rollback_unverified_target",
            details={"target_edition": target_edition},
        )


def _assert_verification_manifest_sha(
    record: Mapping[str, Any] | None,
    *,
    target_edition: str,
    manifest_sha256: str,
) -> None:
    """Cross-check Condition #1 verification record manifest_sha256 against target manifest bytes."""
    if not isinstance(record, Mapping):
        return
    recorded_sha = record.get("manifest_sha256")
    if recorded_sha is None:
        return
    if (
        not isinstance(recorded_sha, str)
        or not recorded_sha.strip()
        or recorded_sha.strip().lower() != manifest_sha256.strip().lower()
    ):
        raise PipelineRejectionError(
            f"Rollback refused (Town CI/CD Condition #1/#2): verification record manifest_sha256 "
            f"does not match target manifest {target_edition!r}",
            code="rollback_verification_sha_mismatch",
            details={"target_edition": target_edition},
        )


def _assert_current_matches(
    current_doc: Mapping[str, Any] | None,
    *,
    target_edition: str,
    expected_current: str | None,
) -> str:
    """Enforce Town CI/CD Automatic Recovery Condition #3 (confirm failed release is still current)."""
    if current_doc is None or not current_doc.get("edition"):
        raise PipelineRejectionError(
            "Rollback refused (Town CI/CD Condition #3): live manifests/current.json is missing",
            code="missing_current_pointer",
        )
    current_edition = validate_edition(str(current_doc["edition"]))
    if expected_current is not None and current_edition != expected_current:
        raise PipelineRejectionError(
            f"Rollback refused (Town CI/CD Condition #3): active edition is {current_edition!r}, "
            f"expected {expected_current!r}; never overwrite a newer deployment",
            code="rollback_current_mismatch",
            details={
                "active_edition": current_edition,
                "expected_current": expected_current,
                "target_edition": target_edition,
            },
        )
    if target_edition == current_edition:
        raise PipelineRejectionError(
            f"Rollback refused: target edition {target_edition!r} is already active",
            code="rollback_noop_same_edition",
            details={"active_edition": current_edition, "target_edition": target_edition},
        )
    return current_edition


def _validate_target_manifest(
    manifest_bytes: bytes,
    *,
    target_edition: str,
    manifest_key: str,
    catalog_root: Path | str | None,
    require_schema_validation: bool,
) -> tuple[dict[str, Any], str]:
    manifest_sha = sha256_hex(manifest_bytes)
    try:
        manifest = parse_json_strict(manifest_bytes.decode("utf-8"), source=manifest_key)
    except (UnicodeDecodeError, ManifestLoadError, RecursionError) as exc:
        raise PipelineRejectionError(
            f"Rollback refused (Town CI/CD Condition #2): target manifest {manifest_key!r} is invalid JSON ({exc})",
            code="rollback_invalid_manifest",
        ) from exc
    assert_max_json_depth(manifest, source=manifest_key, code="rollback_invalid_manifest")
    if not isinstance(manifest, dict):
        raise PipelineRejectionError(
            f"Rollback refused (Town CI/CD Condition #2): target manifest {manifest_key!r} must be a JSON object",
            code="rollback_invalid_manifest",
        )
    if manifest.get("edition") != target_edition:
        raise PipelineRejectionError(
            f"Rollback refused (Town CI/CD Condition #2): manifest edition does not match {target_edition!r}",
            code="rollback_invalid_manifest",
        )
    assets = manifest.get("assets")
    if not isinstance(assets, list) or not assets:
        raise PipelineRejectionError(
            f"Rollback refused (Town CI/CD Condition #2): target manifest {manifest_key!r} has no assets",
            code="rollback_invalid_manifest",
        )

    check_pierkeeper_runtime_urls(manifest)
    if require_schema_validation:
        effective_root: Path | str | None = (
            catalog_root if catalog_root is not None else find_catalog_root()
        )
        if effective_root is None:
            raise PipelineRejectionError(
                "Rollback refused (Town CI/CD Condition #2): catalog_root could not be resolved for schema validation",
                code="rollback_missing_catalog_root",
            )
        try:
            validate_manifest_with_catalog(manifest, catalog_root=effective_root)
        except RecursionError as exc:
            raise PipelineRejectionError(
                f"Rollback refused (Town CI/CD Condition #2): target manifest {manifest_key!r} nesting depth exceeded ({exc})",
                code="rollback_invalid_manifest",
            ) from exc
    return manifest, manifest_sha


def rollback_edition(
    published_dir: Path | str,
    target_edition: str,
    *,
    expected_current: str | None = None,
    catalog_root: Path | str | None = None,
    base_url: str | None = None,
    actor: str = "maps-pipeline-rollback",
    require_schema_validation: bool = True,
    restricted_dir: Path | str | None = None,
) -> dict[str, Any]:
    """Roll back local manifests/current.json to a verified prior edition honoring all 3 CI/CD guards."""
    started = time.monotonic()
    reject_if_restricted_path(published_dir, restricted_dir, label="published_dir")
    pub_root = ensure_safe_directory(published_dir, label="published_dir", create=False)
    reject_if_restricted_path(pub_root, restricted_dir, label="published_dir")

    try:
        validated_target = validate_edition(target_edition)
    except ValueError as exc:
        raise PipelineRejectionError(
            "Invalid target_edition: must match YYYY-MM-DD.<N> with a valid calendar date",
            code="invalid_edition",
        ) from exc

    validated_expected: str | None = None
    if expected_current is not None:
        try:
            validated_expected = validate_edition(expected_current)
        except ValueError as exc:
            raise PipelineRejectionError(
                "Invalid expected_current edition: must match YYYY-MM-DD.<N> with a valid calendar date",
                code="invalid_edition",
            ) from exc

    # Condition 3 (initial check): confirm active edition matches expected_current.
    current_doc = read_current_pointer_local(pub_root)
    current_edition = _assert_current_matches(
        current_doc,
        target_edition=validated_target,
        expected_current=validated_expected,
    )

    # Condition 1: target edition has recorded passing verification.
    ver_record = read_verification_record_local(pub_root, validated_target)
    _assert_passing_verification(ver_record, validated_target)

    # Condition 2: target manifest is valid and EVERY hosted asset exists with exact size/SHA-256/PMTiles header.
    manifest_key = published_manifest_key(validated_target)
    try:
        manifest_bytes = read_bytes_safe(pub_root, manifest_key)
    except FileNotFoundError as exc:
        raise PipelineRejectionError(
            f"Rollback refused (Town CI/CD Condition #2): missing target manifest {manifest_key!r}",
            code="rollback_missing_manifest",
        ) from exc

    manifest, manifest_sha = _validate_target_manifest(
        manifest_bytes,
        target_edition=validated_target,
        manifest_key=manifest_key,
        catalog_root=catalog_root,
        require_schema_validation=require_schema_validation,
    )
    _assert_verification_manifest_sha(
        ver_record,
        target_edition=validated_target,
        manifest_sha256=manifest_sha,
    )

    verified_assets = 0
    total_size_bytes = 0
    for asset in manifest["assets"]:
        if not isinstance(asset, Mapping):
            raise PipelineRejectionError(
                "Rollback refused (Town CI/CD Condition #2): manifest asset entry must be an object",
                code="rollback_invalid_manifest",
            )
        delivery_mode = asset.get("delivery_mode")
        if delivery_mode == "direct":
            continue
        if delivery_mode != "hosted":
            raise PipelineRejectionError(
                f"Rollback refused (Town CI/CD Condition #2): unsupported delivery_mode {delivery_mode!r}",
                code="rollback_invalid_manifest",
            )
        storage_key, asset_id, _asset_ed, filename = resolve_hosted_asset_storage_key(asset)
        expected_sha = str(asset.get("sha256", "")).strip().lower()
        expected_size = asset.get("size_bytes")
        if (
            not _SHA256_RE.match(expected_sha)
            or not isinstance(expected_size, int)
            or isinstance(expected_size, bool)
            or expected_size < 0
        ):
            raise PipelineRejectionError(
                f"Rollback refused (Town CI/CD Condition #2): asset {asset_id!r} missing valid sha256/size_bytes",
                code="rollback_invalid_manifest",
            )
        try:
            actual_size, actual_sha = hash_local_file_safe(pub_root, storage_key)
        except FileNotFoundError as exc:
            raise PipelineRejectionError(
                f"Rollback refused (Town CI/CD Condition #2): missing target asset {storage_key!r}",
                code="rollback_missing_asset",
                details={"storage_key": storage_key, "target_edition": validated_target},
            ) from exc

        if actual_size != expected_size or actual_sha != expected_sha:
            raise PipelineRejectionError(
                f"Rollback refused (Town CI/CD Condition #2): target asset {storage_key!r} failed size/SHA-256 verification",
                code="rollback_asset_corrupted",
                details={"storage_key": storage_key, "target_edition": validated_target},
            )
        if is_pmtiles_asset(asset, filename):
            verify_pmtiles_v3_local_file(pub_root, storage_key, label=storage_key)

        verified_assets += 1
        total_size_bytes += actual_size

    # Condition 3 (re-check and atomically replace pointer under exclusive lock).
    with local_pointer_lock(pub_root):
        latest_current = read_current_pointer_local(pub_root)
        latest_edition = _assert_current_matches(
            latest_current,
            target_edition=validated_target,
            expected_current=validated_expected if validated_expected is not None else current_edition,
        )

        pointer_doc = build_current_pointer(
            validated_target,
            manifest_sha256=manifest_sha,
            previous_edition=latest_edition,
            rollback_edition=validated_target,
            updated_by=actor,
            rolled_back_from=latest_edition,
        )
        write_current_pointer_local(pub_root, pointer_doc)

    duration_s = round(time.monotonic() - started, 6)
    return {
        "ok": True,
        "edition": validated_target,
        "rolled_back_from": latest_edition,
        "previous_edition": latest_edition,
        "manifest_key": manifest_key,
        "manifest_path": pointer_doc["manifest_path"],
        "manifest_sha256": manifest_sha,
        "verified_assets": verified_assets,
        "total_size_bytes": total_size_bytes,
        "pointer": pointer_doc,
        "base_url": base_url,
        "duration_s": duration_s,
    }


def rollback_published_s3(
    published_store: ScopedObjectStore,
    target_edition: str,
    *,
    expected_current: str | None = None,
    expected_etag: str | None = None,
    catalog_root: Path | str | None = None,
    actor: str = "maps-pipeline-rollback",
    require_schema_validation: bool = True,
) -> dict[str, Any]:
    """Roll back S3 manifests/current.json enforcing all 3 Town CI/CD conditions + If-Match CAS."""
    started = time.monotonic()
    if published_store.zone is not BucketZone.PUBLISHED:
        raise PipelineConfigError(
            f"rollback_published_s3 requires a {BucketZone.PUBLISHED.value!r} store",
            code="invalid_store_zone",
        )

    try:
        validated_target = validate_edition(target_edition)
    except ValueError as exc:
        raise PipelineRejectionError(
            "Invalid target_edition: must match YYYY-MM-DD.<N> with a valid calendar date",
            code="invalid_edition",
        ) from exc

    validated_expected: str | None = None
    if expected_current is not None:
        try:
            validated_expected = validate_edition(expected_current)
        except ValueError as exc:
            raise PipelineRejectionError(
                "Invalid expected_current edition: must match YYYY-MM-DD.<N> with a valid calendar date",
                code="invalid_edition",
            ) from exc

    # Condition 3: read live current pointer & ETag.
    current_doc, current_etag = read_current_pointer_s3(published_store)
    current_edition = _assert_current_matches(
        current_doc,
        target_edition=validated_target,
        expected_current=validated_expected,
    )

    # Condition 1: recorded passing verification at manifests/history/<target_edition>.json.
    ver_record = read_verification_record_s3(published_store, validated_target)
    _assert_passing_verification(ver_record, validated_target)

    # Condition 2: target manifest + every hosted asset intact in map-published.
    manifest_key = published_manifest_key(validated_target)
    try:
        m_resp = published_store.get_object(manifest_key)
    except ObjectNotFoundError as exc:
        raise PipelineRejectionError(
            f"Rollback refused (Town CI/CD Condition #2): missing target manifest {manifest_key!r}",
            code="rollback_missing_manifest",
        ) from exc

    manifest, manifest_sha = _validate_target_manifest(
        m_resp.body,
        target_edition=validated_target,
        manifest_key=manifest_key,
        catalog_root=catalog_root,
        require_schema_validation=require_schema_validation,
    )
    _assert_verification_manifest_sha(
        ver_record,
        target_edition=validated_target,
        manifest_sha256=manifest_sha,
    )

    verified_assets = 0
    total_size_bytes = 0
    for asset in manifest["assets"]:
        if not isinstance(asset, Mapping):
            raise PipelineRejectionError(
                "Rollback refused (Town CI/CD Condition #2): manifest asset entry must be an object",
                code="rollback_invalid_manifest",
            )
        delivery_mode = asset.get("delivery_mode")
        if delivery_mode == "direct":
            continue
        if delivery_mode != "hosted":
            raise PipelineRejectionError(
                f"Rollback refused (Town CI/CD Condition #2): unsupported delivery_mode {delivery_mode!r}",
                code="rollback_invalid_manifest",
            )
        storage_key, asset_id, _asset_ed, filename = resolve_hosted_asset_storage_key(asset)
        expected_sha = str(asset.get("sha256", "")).strip().lower()
        expected_size = asset.get("size_bytes")
        if (
            not _SHA256_RE.match(expected_sha)
            or not isinstance(expected_size, int)
            or isinstance(expected_size, bool)
            or expected_size < 0
        ):
            raise PipelineRejectionError(
                f"Rollback refused (Town CI/CD Condition #2): asset {asset_id!r} missing valid sha256/size_bytes",
                code="rollback_invalid_manifest",
            )
        try:
            head = published_store.head_object(storage_key)
        except ObjectNotFoundError as exc:
            raise PipelineRejectionError(
                f"Rollback refused (Town CI/CD Condition #2): missing target asset {storage_key!r}",
                code="rollback_missing_asset",
            ) from exc
        if head.size != expected_size:
            raise PipelineRejectionError(
                f"Rollback refused (Town CI/CD Condition #2): target asset {storage_key!r} size mismatch",
                code="rollback_asset_corrupted",
            )
        hasher = hashlib.sha256()
        actual_size = 0
        with published_store.open_full(storage_key) as stream:
            for chunk in stream:
                hasher.update(chunk)
                actual_size += len(chunk)
        if actual_size != expected_size or hasher.hexdigest() != expected_sha:
            raise PipelineRejectionError(
                f"Rollback refused (Town CI/CD Condition #2): target asset {storage_key!r} checksum mismatch",
                code="rollback_asset_corrupted",
            )
        if is_pmtiles_asset(asset, filename):
            verify_pmtiles_v3_s3_object(
                published_store, storage_key, expected_size, label=storage_key
            )
        verified_assets += 1
        total_size_bytes += actual_size

    # Condition 3 atomic conditional swap with If-Match.
    pointer_doc = build_current_pointer(
        validated_target,
        manifest_sha256=manifest_sha,
        previous_edition=current_edition,
        rollback_edition=validated_target,
        updated_by=actor,
        rolled_back_from=current_edition,
    )
    cas_etag = expected_etag if expected_etag is not None else current_etag
    if not is_valid_strong_etag(cas_etag):
        raise PipelineRejectionError(
            "Rollback refused (Town CI/CD Condition #3): missing or weak ETag on manifests/current.json; "
            "cannot execute atomic If-Match swap",
            code="missing_current_etag",
        )
    try:
        new_meta = write_current_pointer_s3(
            published_store,
            pointer_doc,
            expected_etag=cas_etag,
        )
    except StorageError as exc:
        raise PipelineRejectionError(str(exc), code="rollback_switch_failed") from exc

    duration_s = round(time.monotonic() - started, 6)
    return {
        "ok": True,
        "edition": validated_target,
        "rolled_back_from": current_edition,
        "previous_edition": current_edition,
        "previous_etag": current_etag,
        "new_etag": new_meta.etag,
        "manifest_key": manifest_key,
        "manifest_path": pointer_doc["manifest_path"],
        "manifest_sha256": manifest_sha,
        "verified_assets": verified_assets,
        "total_size_bytes": total_size_bytes,
        "pointer": pointer_doc,
        "duration_s": duration_s,
    }
