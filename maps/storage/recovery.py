"""Isolated edition restoration and verified atomic manifest pointer switching."""

from __future__ import annotations

import hashlib
import json
import os
import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from maps.storage.errors import (
    ObjectNotFoundError,
    PreconditionFailedError,
    StorageError,
    StoragePermissionError,
)
from maps.storage.keys import (
    BucketZone,
    parse_published_edition_key,
    published_current_pointer_key,
    published_edition_key,
    published_manifest_key,
    validate_edition,
    validate_key_for_zone,
)
from maps.storage.sigv4 import sha256_hex
from maps.storage.store import ScopedObjectStore, normalize_strong_etag

_SHA256_RE = re.compile(r"\A[0-9a-f]{64}\Z", re.ASCII)
_O_NOFOLLOW = getattr(os, "O_NOFOLLOW", 0)


@dataclass(frozen=True)
class RestoredAsset:
    """Verification record for one hosted asset restored into an isolated target directory."""

    asset_id: str
    edition: str
    storage_key: str
    local_path: str
    size_bytes: int
    sha256: str


@dataclass(frozen=True)
class RestoreReport:
    """Audit report returned by restore_edition_isolated()."""

    edition: str
    manifest_key: str
    manifest_sha256: str
    target_dir: str
    restored_files: tuple[RestoredAsset, ...]
    skipped_direct_assets: tuple[str, ...]
    total_bytes_restored: int
    verified_checksums: int
    current_edition_before: str | None
    current_etag_before: str | None
    current_edition_after: str | None
    current_etag_after: str | None
    current_pointer_unchanged: bool

    def to_dict(self) -> dict[str, Any]:
        return {
            "edition": self.edition,
            "manifest_key": self.manifest_key,
            "manifest_sha256": self.manifest_sha256,
            "restored_files": [
                {
                    "asset_id": item.asset_id,
                    "edition": item.edition,
                    "storage_key": item.storage_key,
                    "local_path": item.local_path,
                    "size_bytes": item.size_bytes,
                    "sha256": item.sha256,
                }
                for item in self.restored_files
            ],
            "skipped_direct_assets": list(self.skipped_direct_assets),
            "total_bytes_restored": self.total_bytes_restored,
            "verified_checksums": self.verified_checksums,
            "current_edition_before": self.current_edition_before,
            "current_etag_before": self.current_etag_before,
            "current_edition_after": self.current_edition_after,
            "current_etag_after": self.current_etag_after,
            "current_pointer_unchanged": self.current_pointer_unchanged,
        }


@dataclass(frozen=True)
class PointerSwitchResult:
    """Audit record returned by switch_manifest_pointer()."""

    previous_edition: str | None
    previous_etag: str | None
    target_edition: str
    new_etag: str
    verified_assets: int
    actor: str
    switched_at: str


def _resolve_hosted_asset_key(asset: Mapping[str, Any]) -> str:
    asset_id = str(asset.get("id", "")).strip()
    asset_edition = str(asset.get("edition", "")).strip()
    if not asset_id or not asset_edition:
        raise StorageError("Hosted asset descriptor missing 'id' or 'edition'")

    explicit_key = asset.get("storage_key")
    if isinstance(explicit_key, str) and explicit_key.strip():
        key = validate_key_for_zone(BucketZone.PUBLISHED, explicit_key.strip())
        parsed_id, parsed_ed, _ = parse_published_edition_key(key)
        if parsed_id != asset_id or parsed_ed != asset_edition:
            raise StorageError(
                f"Asset storage_key {key!r} does not match id={asset_id!r}, edition={asset_edition!r}"
            )
        return key

    raw_url = asset.get("url")
    if isinstance(raw_url, str) and raw_url.strip():
        url_path = urlsplit(raw_url.strip()).path.lstrip("/")
        if url_path.startswith("v1/maps/"):
            url_path = url_path[len("v1/maps/") :]
        if url_path.startswith("editions/"):
            key = validate_key_for_zone(BucketZone.PUBLISHED, url_path)
            parsed_id, parsed_ed, _ = parse_published_edition_key(key)
            if parsed_id != asset_id or parsed_ed != asset_edition:
                raise StorageError(
                    f"Asset URL path {url_path!r} does not match id={asset_id!r}, edition={asset_edition!r}"
                )
            return key

    filename = asset.get("filename")
    if isinstance(filename, str) and filename.strip():
        return published_edition_key(asset_id, asset_edition, filename.strip())

    raise StorageError(
        f"Cannot resolve published storage key for hosted asset {asset_id!r} ({asset_edition!r})"
    )


def _read_current_pointer(
    store: ScopedObjectStore,
) -> tuple[str | None, str | None]:
    pointer_key = published_current_pointer_key()
    try:
        resp = store.get_object(pointer_key)
    except ObjectNotFoundError:
        return None, None
    try:
        payload = json.loads(resp.body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise StorageError(f"Current pointer {pointer_key!r} contains invalid JSON") from exc
    if not isinstance(payload, dict):
        raise StorageError(f"Current pointer {pointer_key!r} must be a JSON object")
    edition = payload.get("edition")
    if edition is not None:
        if not isinstance(edition, str):
            raise StorageError(f"Current pointer {pointer_key!r} 'edition' must be a string")
        try:
            edition = validate_edition(edition)
        except ValueError as exc:
            raise StorageError(
                f"Current pointer {pointer_key!r} has invalid edition: {exc}"
            ) from exc
    return edition, resp.metadata.etag


def _assert_safe_target_file(target_root: Path, rel_key: str) -> Path:
    parts = rel_key.split("/")
    current = target_root
    for part in parts:
        if not part or part in (".", "..") or ".." in part or part.startswith("."):
            raise StoragePermissionError(
                f"Refusing unsafe relative restore path: {rel_key!r}",
                code="AccessDenied",
                status=403,
            )
        current = current / part
        if current.is_symlink():
            raise StoragePermissionError(
                f"Refusing symlink inside restore target: {rel_key!r}",
                code="AccessDenied",
                status=403,
            )
    resolved = current.resolve(strict=False)
    if not resolved.is_relative_to(target_root):
        raise StoragePermissionError(
            f"Restore path escapes target directory: {rel_key!r}",
            code="AccessDenied",
            status=403,
        )
    return current


def _write_verified_file(dest: Path, data: bytes) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    flags = os.O_CREAT | os.O_TRUNC | os.O_WRONLY | _O_NOFOLLOW
    fd = os.open(dest, flags, 0o600)
    with os.fdopen(fd, "wb") as handle:
        handle.write(data)


def _load_edition_manifest(
    store: ScopedObjectStore, edition: str
) -> tuple[str, bytes, str, dict[str, Any]]:
    manifest_key = published_manifest_key(edition)
    resp = store.get_object(manifest_key)
    manifest_bytes = resp.body
    manifest_sha = sha256_hex(manifest_bytes)
    try:
        manifest = json.loads(manifest_bytes.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise StorageError(f"Manifest {manifest_key!r} is not valid UTF-8 JSON") from exc
    if not isinstance(manifest, dict):
        raise StorageError(f"Manifest {manifest_key!r} must be a JSON object")
    if manifest.get("edition") != edition:
        raise StorageError(
            f"Manifest {manifest_key!r} edition {manifest.get('edition')!r} != expected {edition!r}"
        )
    assets = manifest.get("assets")
    if not isinstance(assets, list) or not assets:
        raise StorageError(f"Manifest {manifest_key!r} must contain a non-empty 'assets' list")
    return manifest_key, manifest_bytes, manifest_sha, manifest


def restore_edition_isolated(
    store: ScopedObjectStore,
    edition: str,
    target_dir: Path | str,
    *,
    allow_existing_target: bool = False,
) -> RestoreReport:
    """Restore an immutable published edition into an isolated directory without mutating live state."""
    if store.zone is not BucketZone.PUBLISHED:
        raise StorageError(
            f"Isolated restore requires a {BucketZone.PUBLISHED.value!r} store, got {store.zone.value!r}"
        )
    validated_edition = validate_edition(edition)

    raw_target = Path(target_dir)
    if raw_target.is_symlink():
        raise StoragePermissionError(
            "Restore target directory must not be a symlink",
            code="AccessDenied",
            status=403,
        )
    if raw_target.exists():
        if not raw_target.is_dir():
            raise StorageError("Restore target path exists and is not a directory")
        if not allow_existing_target and any(raw_target.iterdir()):
            raise StorageError(
                "Restore target directory is non-empty; pass an empty directory or allow_existing_target=True"
            )
    raw_target.mkdir(parents=True, exist_ok=True)
    target_root = raw_target.resolve()

    current_edition_before, current_etag_before = _read_current_pointer(store)

    manifest_key, manifest_bytes, manifest_sha, manifest = _load_edition_manifest(
        store, validated_edition
    )
    manifest_dest = _assert_safe_target_file(target_root, manifest_key)
    _write_verified_file(manifest_dest, manifest_bytes)

    restored: list[RestoredAsset] = []
    skipped_direct: list[str] = []
    total_bytes = len(manifest_bytes)

    for asset in manifest["assets"]:
        if not isinstance(asset, dict):
            raise StorageError("Manifest asset entry must be a JSON object")
        asset_id = str(asset.get("id", "")).strip()
        delivery_mode = asset.get("delivery_mode")
        if delivery_mode == "direct":
            skipped_direct.append(asset_id or "<unknown>")
            continue
        if delivery_mode != "hosted":
            raise StorageError(
                f"Asset {asset_id or '<unknown>'!r} has missing or invalid delivery_mode: "
                f"{delivery_mode!r} (expected 'hosted' or 'direct')"
            )

        storage_key = _resolve_hosted_asset_key(asset)
        expected_sha = str(asset.get("sha256", "")).strip().lower()
        if not _SHA256_RE.match(expected_sha):
            raise StorageError(
                f"Hosted asset {asset_id!r} has missing or invalid sha256 in manifest"
            )
        expected_size = asset.get("size_bytes")
        if not isinstance(expected_size, int) or isinstance(expected_size, bool) or expected_size < 0:
            raise StorageError(
                f"Hosted asset {asset_id!r} has missing or invalid size_bytes in manifest"
            )

        dest_path = _assert_safe_target_file(target_root, storage_key)
        dest_path.parent.mkdir(parents=True, exist_ok=True)

        hasher = hashlib.sha256()
        actual_size = 0
        flags = os.O_CREAT | os.O_TRUNC | os.O_WRONLY | _O_NOFOLLOW
        try:
            with store.open_full(storage_key) as stream:
                fd = os.open(dest_path, flags, 0o600)
                with os.fdopen(fd, "wb") as handle:
                    for chunk in stream:
                        handle.write(chunk)
                        hasher.update(chunk)
                        actual_size += len(chunk)
        except Exception:
            dest_path.unlink(missing_ok=True)
            raise

        actual_sha = hasher.hexdigest()
        if actual_size != expected_size or actual_sha != expected_sha:
            dest_path.unlink(missing_ok=True)
            raise StorageError(
                f"Integrity check failed restoring {storage_key!r}: "
                f"expected size={expected_size} sha256={expected_sha}, "
                f"got size={actual_size} sha256={actual_sha}"
            )

        total_bytes += actual_size
        restored.append(
            RestoredAsset(
                asset_id=asset_id,
                edition=str(asset["edition"]),
                storage_key=storage_key,
                local_path=storage_key,
                size_bytes=actual_size,
                sha256=actual_sha,
            )
        )

    current_edition_after, current_etag_after = _read_current_pointer(store)
    unchanged = (
        current_edition_before == current_edition_after
        and current_etag_before == current_etag_after
    )
    if not unchanged:
        raise StorageError(
            "Active manifests/current.json changed unexpectedly during isolated restore"
        )

    return RestoreReport(
        edition=validated_edition,
        manifest_key=manifest_key,
        manifest_sha256=manifest_sha,
        target_dir=str(target_root),
        restored_files=tuple(restored),
        skipped_direct_assets=tuple(skipped_direct),
        total_bytes_restored=total_bytes,
        verified_checksums=len(restored),
        current_edition_before=current_edition_before,
        current_etag_before=current_etag_before,
        current_edition_after=current_edition_after,
        current_etag_after=current_etag_after,
        current_pointer_unchanged=True,
    )


def switch_manifest_pointer(
    store: ScopedObjectStore,
    target_edition: str,
    *,
    expected_etag: str | None = None,
    actor: str = "steward",
) -> PointerSwitchResult:
    """Verify target edition completeness/hashes and atomically switch manifests/current.json."""
    if store.zone is not BucketZone.PUBLISHED:
        raise StorageError(
            f"Pointer switch requires a {BucketZone.PUBLISHED.value!r} store, got {store.zone.value!r}"
        )
    validated_edition = validate_edition(target_edition)
    if not actor or not actor.strip():
        raise ValueError("actor must be a non-empty string")

    manifest_key, _, manifest_sha, manifest = _load_edition_manifest(
        store, validated_edition
    )

    verified_assets = 0
    for asset in manifest["assets"]:
        if not isinstance(asset, dict):
            raise StorageError("Manifest asset entry must be a JSON object")
        asset_id = str(asset.get("id", "")).strip()
        delivery_mode = asset.get("delivery_mode")
        if delivery_mode == "direct":
            continue
        if delivery_mode != "hosted":
            raise StorageError(
                f"Asset {asset_id or '<unknown>'!r} has missing or invalid delivery_mode: "
                f"{delivery_mode!r} (expected 'hosted' or 'direct')"
            )
        storage_key = _resolve_hosted_asset_key(asset)
        expected_sha = str(asset.get("sha256", "")).strip().lower()
        expected_size = asset.get("size_bytes")
        if (
            not _SHA256_RE.match(expected_sha)
            or not isinstance(expected_size, int)
            or isinstance(expected_size, bool)
            or expected_size < 0
        ):
            raise StorageError(
                f"Hosted asset {asset.get('id')!r} missing valid sha256/size_bytes"
            )

        meta = store.head_object(storage_key)
        if meta.size != expected_size:
            raise StorageError(
                f"Asset {storage_key!r} size mismatch: store={meta.size} manifest={expected_size}"
            )
        recorded_sha = meta.metadata.get("sha256")
        if recorded_sha is not None:
            if recorded_sha.strip().lower() != expected_sha:
                raise StorageError(
                    f"Asset {storage_key!r} sha256 metadata mismatch: "
                    f"store={recorded_sha} manifest={expected_sha}"
                )
        else:
            hasher = hashlib.sha256()
            with store.open_full(storage_key) as stream:
                for chunk in stream:
                    hasher.update(chunk)
            computed = hasher.hexdigest()
            if computed != expected_sha:
                raise StorageError(
                    f"Asset {storage_key!r} content sha256 mismatch: "
                    f"computed={computed} manifest={expected_sha}"
                )
        verified_assets += 1

    previous_edition, current_etag = _read_current_pointer(store)
    if_match: str | None = None
    if_none_match: str | None = None
    if expected_etag is not None:
        raw_expected = str(expected_etag).strip()
        if raw_expected.startswith(("W/", "w/")):
            raise PreconditionFailedError(
                "Weak ETag is not permitted for conditional If-Match pointer switch",
                code="PreconditionFailed",
                status=412,
            )
        if not raw_expected:
            raise ValueError("expected_etag must be a non-empty strong ETag")
        if_match = normalize_strong_etag(raw_expected)
    elif current_etag is not None:
        if_match = normalize_strong_etag(current_etag)
    else:
        if_none_match = "*"

    switched_at = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    pointer_doc = {
        "schema_version": 1,
        "edition": validated_edition,
        "manifest_key": manifest_key,
        "manifest_sha256": manifest_sha,
        "previous_edition": previous_edition,
        "updated_at": switched_at,
        "updated_by": actor.strip(),
    }
    pointer_bytes = (json.dumps(pointer_doc, indent=2, sort_keys=True) + "\n").encode("utf-8")
    new_meta = store.put_object(
        published_current_pointer_key(),
        pointer_bytes,
        content_type="application/json",
        metadata={"sha256": sha256_hex(pointer_bytes), "edition": validated_edition},
        if_match=if_match,
        if_none_match=if_none_match,
    )

    return PointerSwitchResult(
        previous_edition=previous_edition,
        previous_etag=current_etag,
        target_edition=validated_edition,
        new_etag=new_meta.etag,
        verified_assets=verified_assets,
        actor=actor.strip(),
        switched_at=switched_at,
    )
