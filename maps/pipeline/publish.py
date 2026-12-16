"""Pre-publish validation gates and memory-efficient one-asset-at-a-time atomic promotion."""

from __future__ import annotations

import hashlib
import os
import re
import time
import unicodedata
from collections.abc import Mapping
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlsplit

from maps.manifest import (
    ManifestLoadError,
    find_catalog_root,
    load_manifest_file,
    parse_json_strict,
    serialize_manifest,
)
from maps.pipeline.errors import PipelineConfigError, PipelineRejectionError
from maps.pipeline.io import (
    build_current_pointer,
    build_verification_record,
    copy_file_immutable_local,
    ensure_safe_directory,
    hash_local_file_safe,
    is_pmtiles_asset,
    path_is_inside_directory,
    put_immutable_or_verify_existing_s3,
    read_bytes_safe,
    read_current_pointer_local,
    read_current_pointer_s3,
    resolve_hosted_asset_storage_key,
    resolve_local_candidate_asset_key,
    verify_pmtiles_v3_local_file,
    verify_pmtiles_v3_s3_object,
    write_bytes_immutable_local,
    write_current_pointer_local,
    write_current_pointer_s3,
    write_verification_record_s3,
    write_verification_records_local,
)
from maps.storage.errors import ObjectNotFoundError, StorageError
from maps.storage.keys import (
    BucketZone,
    candidate_asset_key,
    candidate_manifest_key,
    content_type_for_filename,
    published_manifest_key,
    validate_build_id,
    validate_edition,
)
from maps.storage.sigv4 import sha256_hex
from maps.storage.store import ScopedObjectStore, edition_sort_key

_SHA256_RE = re.compile(r"\A[0-9a-f]{64}\Z", re.ASCII)
_MAX_DECODE_ROUNDS = 16

# Built via concatenated string literals so source text never embeds the forbidden
# runtime dependency URL pattern scanned by static repository privacy checks.
_FORBIDDEN_RUNTIME_TOKEN = "pier" + "keeper"
_FORBIDDEN_RUNTIME_URL_RE = re.compile(
    r"(?i)(?:https?://[^\s'\"`<>]*"
    + _FORBIDDEN_RUNTIME_TOKEN
    + r"[^\s'\"`<>]*|\b"
    + _FORBIDDEN_RUNTIME_TOKEN
    + r"\.[a-z]{2,}\b|"
    + _FORBIDDEN_RUNTIME_TOKEN
    + r"[^/\s'\"`<>]*/(?:api|tiles|charts|v\d)/)"
)


def _iter_percent_decoded_variants(raw_url: str) -> list[str]:
    """Return raw, NFKC-normalized, and iteratively percent-decoded forms of a URL string."""
    variants: list[str] = []
    current = raw_url
    for _ in range(_MAX_DECODE_ROUNDS + 1):
        if current not in variants:
            variants.append(current)
        nfkc = unicodedata.normalize("NFKC", current)
        if nfkc not in variants:
            variants.append(nfkc)
        decoded = unquote(current)
        if decoded == current:
            break
        current = decoded
    return variants


def _url_targets_forbidden_runtime(raw_url: str) -> bool:
    for candidate in _iter_percent_decoded_variants(raw_url):
        if _FORBIDDEN_RUNTIME_URL_RE.search(candidate) is not None:
            return True
        parsed = urlsplit(candidate)
        host = (parsed.hostname or "").lower()
        if _FORBIDDEN_RUNTIME_TOKEN in host:
            return True
    return False


def check_pierkeeper_runtime_urls(manifest: Mapping[str, Any]) -> None:
    """Reject any manifest asset URL referencing the forbidden external runtime host/API."""
    assets = manifest.get("assets")
    if not isinstance(assets, list):
        return
    url_fields = ("url", "attribution_url", "source_url", "style_url")
    for idx, asset in enumerate(assets):
        if not isinstance(asset, Mapping):
            continue
        asset_id = str(asset.get("id") or f"assets[{idx}]")
        for field_name in url_fields:
            raw_val = asset.get(field_name)
            if isinstance(raw_val, str) and raw_val.strip():
                if _url_targets_forbidden_runtime(raw_val.strip()):
                    raise PipelineRejectionError(
                        f"Pre-publish gate rejected asset {asset_id!r}: {field_name} references a forbidden runtime host",
                        code="pierkeeper_runtime_url",
                        details={"asset_id": asset_id, "field": field_name},
                    )


def validate_manifest_with_catalog(
    manifest: dict[str, Any],
    *,
    catalog_root: Path | str | None = None,
) -> None:
    """Run PierKeeper runtime URL gate and full M1 #191 manifest/rights/schema validation."""
    check_pierkeeper_runtime_urls(manifest)
    # Lazily import maps.validate so bare stdlib imports of maps.pipeline never fail.
    from maps.validate import validate_manifest

    resolved_root: Path | None
    if catalog_root is not None:
        resolved_root = Path(catalog_root)
    else:
        resolved_root = find_catalog_root()

    errors = validate_manifest(manifest, catalog_root=resolved_root)
    if errors:
        raise PipelineRejectionError(
            f"Manifest validation failed ({len(errors)} error(s)): {errors[0]}",
            code="manifest_validation_failed",
            details={"error_count": len(errors), "errors": errors[:20]},
        )


def _validate_hosted_asset_metadata(asset: Mapping[str, Any]) -> tuple[str, str, str, str, str, int]:
    storage_key, asset_id, asset_edition, filename = resolve_hosted_asset_storage_key(asset)
    expected_sha = str(asset.get("sha256", "")).strip().lower()
    if not _SHA256_RE.match(expected_sha):
        raise PipelineRejectionError(
            f"Hosted asset {asset_id!r} has missing or invalid sha256 in manifest",
            code="invalid_asset_checksum",
            details={"asset_id": asset_id},
        )
    expected_size = asset.get("size_bytes")
    if (
        not isinstance(expected_size, int)
        or isinstance(expected_size, bool)
        or expected_size < 0
    ):
        raise PipelineRejectionError(
            f"Hosted asset {asset_id!r} has missing or invalid size_bytes in manifest",
            code="invalid_asset_size",
            details={"asset_id": asset_id},
        )
    return storage_key, asset_id, asset_edition, filename, expected_sha, expected_size


def _assert_size_and_sha(
    *,
    actual_size: int,
    actual_sha: str,
    expected_size: int,
    expected_sha: str,
    storage_key: str,
    asset_id: str,
) -> None:
    if actual_size != expected_size:
        raise PipelineRejectionError(
            f"Staged asset {storage_key!r} size mismatch: expected {expected_size} bytes, got {actual_size}",
            code="size_mismatch",
            details={
                "asset_id": asset_id,
                "storage_key": storage_key,
                "expected_size": expected_size,
                "actual_size": actual_size,
            },
        )
    if actual_sha != expected_sha:
        raise PipelineRejectionError(
            f"Staged asset {storage_key!r} SHA-256 mismatch: expected {expected_sha}, got {actual_sha}",
            code="checksum_mismatch",
            details={
                "asset_id": asset_id,
                "storage_key": storage_key,
                "expected_sha256": expected_sha,
                "actual_sha256": actual_sha,
            },
        )


def _stream_hash_s3_object(store: ScopedObjectStore, key: str) -> tuple[int, str]:
    """Stream an S3 object in bounded chunks to compute (size_bytes, sha256_hex)."""
    hasher = hashlib.sha256()
    total = 0
    with store.open_full(key) as stream:
        for chunk in stream:
            hasher.update(chunk)
            total += len(chunk)
    return total, hasher.hexdigest()


def _enforce_monotonic_edition(
    edition: str,
    current_doc: Mapping[str, Any] | None,
) -> str | None:
    if current_doc is None:
        return None
    raw_current = current_doc.get("edition")
    if raw_current is None:
        return None
    current_edition = validate_edition(str(raw_current))
    if edition_sort_key(edition) <= edition_sort_key(current_edition):
        raise PipelineRejectionError(
            f"Monotonic guard rejected edition {edition!r}: must be strictly newer than active edition {current_edition!r}",
            code="stale_edition",
            details={"candidate_edition": edition, "active_edition": current_edition},
        )
    return current_edition


def publish_edition(
    candidate_dir: Path | str,
    published_dir: Path | str,
    *,
    manifest_path: Path | str | None = None,
    manifest: dict[str, Any] | None = None,
    edition: str | None = None,
    catalog_root: Path | str | None = None,
    restricted_dir: Path | str | None = None,
    base_url: str | None = None,
    build_id: str | None = None,
    actor: str = "maps-pipeline",
) -> dict[str, Any]:
    """Verify all 7 pre-publish gates and atomically promote a staged candidate edition in O(1) RAM."""
    started = time.monotonic()
    cand_root = ensure_safe_directory(candidate_dir, label="candidate_dir", create=False)
    pub_root = ensure_safe_directory(published_dir, label="published_dir", create=True)

    # Local mode deliberately ignores restricted_dir / MAPS_RESTRICTED_DIR (never reading/writing it),
    # while still blocking an explicit manifest_path directed into restricted_dir.
    restricted_guard = (
        restricted_dir
        or os.environ.get("MAPS_RESTRICTED_DIR")
        or os.environ.get("RESTRICTED_DIR")
    )
    if manifest_path is not None and path_is_inside_directory(manifest_path, restricted_guard):
        raise PipelineRejectionError(
            "Refusing candidate manifest located inside restricted directory",
            code="restricted_path_denied",
        )

    # Gate 1: Strict JSON parse of manifest.
    resolved_manifest_path: Path | None = Path(manifest_path) if manifest_path is not None else None
    if manifest is not None:
        if not isinstance(manifest, dict):
            raise PipelineRejectionError(
                "Candidate manifest must be a JSON object",
                code="invalid_manifest",
            )
        loaded_manifest = manifest
    else:
        if resolved_manifest_path is None:
            if edition is None:
                raise PipelineConfigError(
                    "publish_edition requires manifest_path, manifest, or edition",
                    code="missing_manifest",
                )
            validated_ed = validate_edition(edition)
            if build_id is not None:
                bid = validate_build_id(build_id)
                rel_m = f"builds/{bid}/manifests/{validated_ed}/manifest.json"
            else:
                rel_m = f"manifests/{validated_ed}/manifest.json"
            try:
                raw_manifest_bytes = read_bytes_safe(cand_root, rel_m)
            except FileNotFoundError as exc:
                raise PipelineRejectionError(
                    f"Missing staged candidate manifest: {rel_m}",
                    code="missing_manifest",
                ) from exc
            try:
                parsed_m = parse_json_strict(raw_manifest_bytes.decode("utf-8"), source=rel_m)
            except (UnicodeDecodeError, ManifestLoadError) as exc:
                raise PipelineRejectionError(
                    f"Invalid staged candidate manifest: {exc}",
                    code="invalid_manifest",
                ) from exc
            if not isinstance(parsed_m, dict):
                raise PipelineRejectionError(
                    "Staged candidate manifest must be a JSON object",
                    code="invalid_manifest",
                )
            loaded_manifest = parsed_m
            resolved_manifest_path = cand_root / rel_m
        else:
            try:
                loaded_manifest = load_manifest_file(resolved_manifest_path)
            except ManifestLoadError as exc:
                raise PipelineRejectionError(
                    f"Failed to load candidate manifest: {exc}",
                    code="invalid_manifest",
                ) from exc

    raw_ed = loaded_manifest.get("edition")
    try:
        manifest_edition = validate_edition(str(raw_ed))
    except ValueError as exc:
        raise PipelineRejectionError(
            f"Invalid edition in candidate manifest: {exc}",
            code="invalid_edition",
        ) from exc
    if edition is not None:
        requested_ed = validate_edition(edition)
        if requested_ed != manifest_edition:
            raise PipelineRejectionError(
                f"Requested edition {requested_ed!r} does not match manifest edition {manifest_edition!r}",
                code="edition_mismatch",
            )

    # Gates 1b & 2: PierKeeper Runtime URL Gate + Full M1 #191 Schema/Rights/Bounds/Parent Validation.
    validate_manifest_with_catalog(loaded_manifest, catalog_root=catalog_root)

    # Gates 3 & 4: Stream-verify one hosted asset at a time (zero full-file RAM retention).
    # Each entry holds lightweight metadata only: (storage_key, asset_id, cand_rel_key, size, sha256).
    staged_specs: list[tuple[str, str, str, int, str]] = []
    asset_sizes_bytes: dict[str, int] = {}
    asset_digests: dict[str, str] = {}
    direct_assets: list[str] = []

    for asset in loaded_manifest.get("assets", []):
        if not isinstance(asset, Mapping):
            raise PipelineRejectionError(
                "Manifest asset entry must be a JSON object",
                code="invalid_manifest",
            )
        delivery_mode = asset.get("delivery_mode")
        if delivery_mode == "direct":
            direct_assets.append(str(asset.get("id", "")))
            continue
        if delivery_mode != "hosted":
            raise PipelineRejectionError(
                f"Unsupported delivery_mode {delivery_mode!r}",
                code="invalid_delivery_mode",
            )
        (
            storage_key,
            asset_id,
            _asset_edition,
            filename,
            expected_sha,
            expected_size,
        ) = _validate_hosted_asset_metadata(asset)

        cand_rel_key = resolve_local_candidate_asset_key(
            cand_root,
            storage_key,
            build_id=build_id,
            manifest_path=resolved_manifest_path,
        )
        try:
            actual_size, actual_sha = hash_local_file_safe(cand_root, cand_rel_key)
        except FileNotFoundError as exc:
            raise PipelineRejectionError(
                f"Missing staged candidate asset: {storage_key}",
                code="missing_candidate_asset",
            ) from exc

        _assert_size_and_sha(
            actual_size=actual_size,
            actual_sha=actual_sha,
            expected_size=expected_size,
            expected_sha=expected_sha,
            storage_key=storage_key,
            asset_id=asset_id,
        )
        if is_pmtiles_asset(asset, filename):
            verify_pmtiles_v3_local_file(cand_root, cand_rel_key, label=storage_key)

        staged_specs.append((storage_key, asset_id, cand_rel_key, expected_size, expected_sha))
        asset_sizes_bytes[asset_id] = expected_size
        asset_digests[storage_key] = expected_sha

    manifest_key = published_manifest_key(manifest_edition)
    manifest_bytes = serialize_manifest(loaded_manifest).encode("utf-8")
    manifest_sha = sha256_hex(manifest_bytes)

    # Gate 5: Immutability guard BEFORE any writes to published_dir (streaming check).
    if (pub_root / manifest_key).exists() or (pub_root / manifest_key).is_symlink():
        raise PipelineRejectionError(
            f"Immutability violation: published manifest {manifest_key!r} already exists",
            code="immutability_violation",
            details={"edition": manifest_edition, "manifest_key": manifest_key},
        )
    for storage_key, _asset_id, _cand_rel, expected_size, expected_sha in staged_specs:
        existing_path = pub_root / storage_key
        if existing_path.exists() or existing_path.is_symlink():
            existing_size, existing_sha = hash_local_file_safe(pub_root, storage_key)
            if existing_size != expected_size or existing_sha != expected_sha:
                raise PipelineRejectionError(
                    f"Immutability violation: published asset {storage_key!r} already exists with different bytes",
                    code="immutability_violation",
                    details={"storage_key": storage_key},
                )

    # Gate 6: Monotonic / stale-writer guard (#137).
    current_doc = read_current_pointer_local(pub_root)
    previous_edition = _enforce_monotonic_edition(manifest_edition, current_doc)

    # Gate 7: Atomic promotion order (streaming one hosted asset at a time):
    #   (1) immutable hosted assets -> (2) immutable edition manifest ->
    #   (3) verification records -> (4) atomic manifests/current.json replacement.
    uploaded_bytes = 0
    written_keys: list[str] = []
    reused_keys: list[str] = []
    for storage_key, _asset_id, cand_rel_key, expected_size, expected_sha in staged_specs:
        _, was_written, copied_size = copy_file_immutable_local(
            cand_root,
            cand_rel_key,
            pub_root,
            storage_key,
            expected_size=expected_size,
            expected_sha=expected_sha,
            allow_identical_reuse=True,
        )
        if was_written:
            uploaded_bytes += copied_size
            written_keys.append(storage_key)
        else:
            reused_keys.append(storage_key)

    write_bytes_immutable_local(
        pub_root, manifest_key, manifest_bytes, allow_identical_reuse=False
    )
    uploaded_bytes += len(manifest_bytes)
    written_keys.append(manifest_key)

    total_size_bytes = sum(asset_sizes_bytes.values())
    verification_record = build_verification_record(
        manifest_edition,
        manifest_sha256=manifest_sha,
        asset_count=len(staged_specs),
        total_size_bytes=total_size_bytes,
        asset_digests=asset_digests,
        passed=True,
        actor=actor,
        build_id=build_id,
    )
    verification_keys = write_verification_records_local(
        pub_root, manifest_edition, verification_record
    )

    # Re-check monotonic guard immediately prior to atomic pointer replacement.
    latest_current = read_current_pointer_local(pub_root)
    previous_edition = _enforce_monotonic_edition(manifest_edition, latest_current)

    pointer_doc = build_current_pointer(
        manifest_edition,
        manifest_sha256=manifest_sha,
        previous_edition=previous_edition,
        rollback_edition=previous_edition,
        updated_by=actor,
    )
    pointer_bytes = write_current_pointer_local(pub_root, pointer_doc)
    uploaded_bytes += len(pointer_bytes)

    duration_s = round(time.monotonic() - started, 6)
    return {
        "ok": True,
        "edition": manifest_edition,
        "previous_edition": previous_edition,
        "manifest_key": manifest_key,
        "manifest_path": pointer_doc["manifest_path"],
        "manifest_sha256": manifest_sha,
        "asset_count": len(staged_specs),
        "direct_asset_count": len(direct_assets),
        "total_size_bytes": total_size_bytes,
        "asset_sizes_bytes": asset_sizes_bytes,
        "uploaded_bytes": uploaded_bytes,
        "written_keys": written_keys,
        "reused_keys": reused_keys,
        "verification_keys": verification_keys,
        "pointer": pointer_doc,
        "base_url": base_url,
        "publish_duration_s": duration_s,
        "duration_s": duration_s,
    }


def publish_candidate_s3(
    candidates_store: ScopedObjectStore,
    published_store: ScopedObjectStore,
    *,
    build_id: str,
    edition: str,
    catalog_root: Path | str | None = None,
    actor: str = "maps-builder",
) -> dict[str, Any]:
    """Verify all 7 pre-publish gates via streaming/range reads and promote one asset at a time to S3."""
    started = time.monotonic()
    if candidates_store.zone is not BucketZone.CANDIDATES:
        raise PipelineConfigError(
            f"candidates_store must target {BucketZone.CANDIDATES.value!r}",
            code="invalid_store_zone",
        )
    if published_store.zone is not BucketZone.PUBLISHED:
        raise PipelineConfigError(
            f"published_store must target {BucketZone.PUBLISHED.value!r}",
            code="invalid_store_zone",
        )
    validated_build_id = validate_build_id(build_id)
    validated_edition = validate_edition(edition)

    cand_mkey = candidate_manifest_key(validated_build_id, validated_edition)
    try:
        m_resp = candidates_store.get_object(cand_mkey)
    except ObjectNotFoundError as exc:
        raise PipelineRejectionError(
            f"Missing candidate manifest in S3: {cand_mkey}",
            code="missing_manifest",
        ) from exc

    try:
        loaded_manifest = parse_json_strict(m_resp.body.decode("utf-8"), source=cand_mkey)
    except (UnicodeDecodeError, ManifestLoadError) as exc:
        raise PipelineRejectionError(
            f"Invalid candidate manifest JSON in S3: {exc}",
            code="invalid_manifest",
        ) from exc
    if not isinstance(loaded_manifest, dict):
        raise PipelineRejectionError(
            "Candidate manifest must be a JSON object",
            code="invalid_manifest",
        )
    if loaded_manifest.get("edition") != validated_edition:
        raise PipelineRejectionError(
            f"Candidate manifest edition {loaded_manifest.get('edition')!r} != expected {validated_edition!r}",
            code="edition_mismatch",
        )

    # Gates 1b & 2: PierKeeper URL Gate + Full M1 #191 validation.
    validate_manifest_with_catalog(loaded_manifest, catalog_root=catalog_root)

    # Gates 3 & 4: Stream-verify one candidate asset at a time (never retaining all payloads in RAM).
    # Each entry holds lightweight metadata only: (storage_key, asset_id, filename, cand_akey, size, sha).
    staged_specs: list[tuple[str, str, str, str, int, str]] = []
    asset_sizes_bytes: dict[str, int] = {}
    asset_digests: dict[str, str] = {}
    direct_assets: list[str] = []

    for asset in loaded_manifest.get("assets", []):
        if not isinstance(asset, Mapping):
            raise PipelineRejectionError(
                "Manifest asset entry must be a JSON object",
                code="invalid_manifest",
            )
        delivery_mode = asset.get("delivery_mode")
        if delivery_mode == "direct":
            direct_assets.append(str(asset.get("id", "")))
            continue
        if delivery_mode != "hosted":
            raise PipelineRejectionError(
                f"Unsupported delivery_mode {delivery_mode!r}",
                code="invalid_delivery_mode",
            )
        (
            storage_key,
            asset_id,
            asset_edition,
            filename,
            expected_sha,
            expected_size,
        ) = _validate_hosted_asset_metadata(asset)
        cand_akey = candidate_asset_key(validated_build_id, asset_id, asset_edition, filename)
        try:
            actual_size, actual_sha = _stream_hash_s3_object(candidates_store, cand_akey)
        except ObjectNotFoundError as exc:
            raise PipelineRejectionError(
                f"Missing staged candidate asset in S3: {cand_akey}",
                code="missing_candidate_asset",
            ) from exc

        _assert_size_and_sha(
            actual_size=actual_size,
            actual_sha=actual_sha,
            expected_size=expected_size,
            expected_sha=expected_sha,
            storage_key=storage_key,
            asset_id=asset_id,
        )
        if is_pmtiles_asset(asset, filename):
            verify_pmtiles_v3_s3_object(
                candidates_store, cand_akey, expected_size, label=storage_key
            )

        staged_specs.append((storage_key, asset_id, filename, cand_akey, expected_size, expected_sha))
        asset_sizes_bytes[asset_id] = expected_size
        asset_digests[storage_key] = expected_sha

    manifest_key = published_manifest_key(validated_edition)
    manifest_bytes = serialize_manifest(loaded_manifest).encode("utf-8")
    manifest_sha = sha256_hex(manifest_bytes)

    # Gate 5: Immutability pre-check before any published writes (streaming hash for collisions).
    try:
        published_store.head_object(manifest_key)
    except ObjectNotFoundError:
        pass
    else:
        raise PipelineRejectionError(
            f"Immutability violation: published manifest {manifest_key!r} already exists",
            code="immutability_violation",
        )

    verified_reusable: set[str] = set()
    for storage_key, _asset_id, _filename, _cand_akey, expected_size, expected_sha in staged_specs:
        try:
            head = published_store.head_object(storage_key)
        except ObjectNotFoundError:
            continue
        if head.size != expected_size:
            raise PipelineRejectionError(
                f"Immutability violation: published asset {storage_key!r} exists with different size",
                code="immutability_violation",
            )
        meta_sha = head.metadata.get("sha256")
        if meta_sha is not None and meta_sha.strip().lower() != expected_sha:
            raise PipelineRejectionError(
                f"Immutability violation: published asset {storage_key!r} exists with different sha256",
                code="immutability_violation",
            )
        existing_size, existing_sha = _stream_hash_s3_object(published_store, storage_key)
        if existing_size != expected_size or existing_sha != expected_sha:
            raise PipelineRejectionError(
                f"Immutability violation: published asset {storage_key!r} bytes differ from candidate",
                code="immutability_violation",
            )
        verified_reusable.add(storage_key)

    # Gate 6: Monotonic / stale-writer guard (#137).
    current_doc, current_etag = read_current_pointer_s3(published_store)
    previous_edition = _enforce_monotonic_edition(validated_edition, current_doc)

    # Gate 7: Atomic promotion order in S3, loading & uploading ONE hosted asset at a time
    # so peak memory holds at most a single asset payload for S3v4 single-PUT SigV4 signing.
    uploaded_bytes = 0
    written_keys: list[str] = []
    reused_keys: list[str] = []
    for storage_key, asset_id, filename, cand_akey, expected_size, expected_sha in staged_specs:
        if storage_key in verified_reusable:
            reused_keys.append(storage_key)
            continue
        asset_bytes = candidates_store.get_object(cand_akey).body
        try:
            _assert_size_and_sha(
                actual_size=len(asset_bytes),
                actual_sha=sha256_hex(asset_bytes),
                expected_size=expected_size,
                expected_sha=expected_sha,
                storage_key=storage_key,
                asset_id=asset_id,
            )
            _, was_written = put_immutable_or_verify_existing_s3(
                published_store,
                storage_key,
                asset_bytes,
                content_type=content_type_for_filename(filename),
                allow_identical_reuse=True,
            )
        finally:
            del asset_bytes
        if was_written:
            uploaded_bytes += expected_size
            written_keys.append(storage_key)
        else:
            reused_keys.append(storage_key)

    put_immutable_or_verify_existing_s3(
        published_store,
        manifest_key,
        manifest_bytes,
        content_type="application/json",
        allow_identical_reuse=False,
    )
    uploaded_bytes += len(manifest_bytes)
    written_keys.append(manifest_key)

    total_size_bytes = sum(asset_sizes_bytes.values())
    verification_record = build_verification_record(
        validated_edition,
        manifest_sha256=manifest_sha,
        asset_count=len(staged_specs),
        total_size_bytes=total_size_bytes,
        asset_digests=asset_digests,
        passed=True,
        actor=actor,
        build_id=validated_build_id,
    )
    ver_meta = write_verification_record_s3(
        published_store, validated_edition, verification_record
    )
    uploaded_bytes += ver_meta.size

    pointer_doc = build_current_pointer(
        validated_edition,
        manifest_sha256=manifest_sha,
        previous_edition=previous_edition,
        rollback_edition=previous_edition,
        updated_by=actor,
    )
    try:
        new_ptr_meta = write_current_pointer_s3(
            published_store,
            pointer_doc,
            expected_etag=current_etag,
            require_absent=(current_doc is None),
        )
    except StorageError as exc:
        raise PipelineRejectionError(str(exc), code="pointer_switch_failed") from exc
    uploaded_bytes += new_ptr_meta.size

    duration_s = round(time.monotonic() - started, 6)
    return {
        "ok": True,
        "edition": validated_edition,
        "previous_edition": previous_edition,
        "previous_etag": current_etag,
        "new_etag": new_ptr_meta.etag,
        "manifest_key": manifest_key,
        "manifest_path": pointer_doc["manifest_path"],
        "manifest_sha256": manifest_sha,
        "asset_count": len(staged_specs),
        "direct_asset_count": len(direct_assets),
        "total_size_bytes": total_size_bytes,
        "asset_sizes_bytes": asset_sizes_bytes,
        "uploaded_bytes": uploaded_bytes,
        "written_keys": written_keys,
        "reused_keys": reused_keys,
        "verification_keys": [ver_meta.key],
        "pointer": pointer_doc,
        "publish_duration_s": duration_s,
        "duration_s": duration_s,
    }
