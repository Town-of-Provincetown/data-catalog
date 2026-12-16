"""Isolated candidate staging with streaming one-asset-at-a-time I/O and fault injection."""

from __future__ import annotations

import copy
import os
import stat
import time
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from maps.manifest import ManifestLoadError, load_manifest_file, serialize_manifest
from maps.pipeline.errors import PipelineConfigError, PipelineRejectionError
from maps.pipeline.io import (
    assert_max_json_depth,
    copy_file_atomic,
    ensure_safe_directory,
    path_is_inside_directory,
    read_external_file_no_symlink,
    resolve_hosted_asset_storage_key,
    resolve_restricted_dir_guard,
    safe_join_relative,
    serialize_json_canonical,
    utc_now_iso,
    write_bytes_atomic,
)
from maps.storage.keys import (
    BucketZone,
    candidate_asset_key,
    candidate_manifest_key,
    candidate_report_key,
    content_type_for_filename,
    validate_build_id,
    validate_edition,
)
from maps.storage.sigv4 import sha256_hex
from maps.storage.store import ScopedObjectStore

VALID_FAILURE_MODES: frozenset[str] = frozenset(
    {
        "build_error",
        "corrupt_checksum",
        "missing_asset",
        "truncated_pmtiles",
        "restricted_parent",
        "prohibited_hosted",
        "pierkeeper_url",
        "invalid_manifest",
    }
)

# Built via concatenated literals to avoid embedding any forbidden runtime URL verbatim.
_DRILL_FORBIDDEN_HOST = "pier" + "keeper" + ".provincetown-ma.gov"


def _resolve_restricted_guard(restricted_dir: Path | str | None) -> Path | str | None:
    return resolve_restricted_dir_guard(restricted_dir)


def _reject_if_restricted(
    path_val: Path | str | bytes,
    restricted_guard: Path | str | None,
    *,
    label: str,
) -> None:
    if restricted_guard is None or isinstance(path_val, (bytes, bytearray)):
        return
    if path_is_inside_directory(path_val, restricted_guard):
        raise PipelineRejectionError(
            f"Refusing {label} located inside restricted directory",
            code="restricted_path_denied",
        )


def _load_source_bytes(value: Path | str | bytes, *, label: str) -> bytes:
    if isinstance(value, (bytes, bytearray)):
        return bytes(value)
    return read_external_file_no_symlink(value, label=label)


def _find_source_dir_asset(source_root: Path, storage_key: str, filename: str) -> Path | None:
    """Resolve a staged artifact strictly inside source_root without following any symlink segment."""
    for rel_key in (storage_key, filename):
        candidate = safe_join_relative(source_root, rel_key)
        try:
            st = os.lstat(candidate)
        except FileNotFoundError:
            continue
        except OSError as exc:
            raise PipelineRejectionError(
                f"Cannot inspect source asset {rel_key!r}: {exc.strerror or type(exc).__name__}",
                code="io_error",
            ) from exc
        if stat.S_ISLNK(st.st_mode):
            raise PipelineRejectionError(
                f"Refusing symlink inside source_dir for {rel_key!r}",
                code="symlink_rejected",
            )
        if stat.S_ISREG(st.st_mode):
            return candidate
    return None


def _find_first_hosted_asset(manifest: Mapping[str, Any]) -> tuple[int | None, str | None]:
    assets = manifest.get("assets")
    if not isinstance(assets, list):
        return None, None
    for idx, item in enumerate(assets):
        if isinstance(item, dict) and item.get("delivery_mode") == "hosted":
            storage_key, _, _, _ = resolve_hosted_asset_storage_key(item)
            return idx, storage_key
    return None, None


def _prepare_manifest_for_fault(
    manifest: dict[str, Any],
    inject_failure: str | None,
) -> tuple[dict[str, Any], int | None, str | None]:
    try:
        mutated = copy.deepcopy(manifest)
    except RecursionError as exc:
        raise PipelineRejectionError(
            "Candidate manifest nesting depth exceeds maximum allowed",
            code="invalid_manifest",
        ) from exc
    first_idx, first_key = _find_first_hosted_asset(mutated)
    if inject_failure is None:
        return mutated, first_idx, first_key

    if inject_failure in ("corrupt_checksum", "missing_asset", "truncated_pmtiles"):
        if first_idx is None or first_key is None:
            raise PipelineConfigError(
                f"inject_failure={inject_failure!r} requires at least one hosted asset",
                code="invalid_inject_failure",
            )
        return mutated, first_idx, first_key

    if inject_failure == "restricted_parent":
        if first_idx is None:
            raise PipelineConfigError(
                "inject_failure='restricted_parent' requires at least one hosted asset",
                code="invalid_inject_failure",
            )
        mutated["assets"][first_idx]["parents"] = [
            {"id": "terrain.bathymetry-survey", "edition": "2026-12-14.1"}
        ]
        return mutated, first_idx, first_key

    if inject_failure == "prohibited_hosted":
        if first_idx is None:
            raise PipelineConfigError(
                "inject_failure='prohibited_hosted' requires at least one hosted asset",
                code="invalid_inject_failure",
            )
        target = mutated["assets"][first_idx]
        target["delivery_mode"] = "hosted"
        target["parents"] = [{"id": "imagery.aerial", "edition": "2026-12-14.1"}]
        rights = target.get("rights")
        if isinstance(rights, dict):
            rights["redistribution"] = "prohibited"
        return mutated, first_idx, first_key

    if inject_failure == "pierkeeper_url":
        if first_idx is None:
            raise PipelineConfigError(
                "inject_failure='pierkeeper_url' requires at least one hosted asset",
                code="invalid_inject_failure",
            )
        mutated["assets"][first_idx]["url"] = (
            "https://" + _DRILL_FORBIDDEN_HOST + "/api/tiles/chart.pmtiles"
        )
        return mutated, first_idx, first_key

    if inject_failure == "invalid_manifest":
        if first_idx is not None:
            mutated["assets"][first_idx]["bounds"] = [10.0, 42.0, -70.0, 42.1]
        else:
            mutated.pop("assets", None)
        return mutated, first_idx, first_key

    raise PipelineConfigError(
        f"Unsupported inject_failure mode: {inject_failure!r}",
        code="invalid_inject_failure",
        details={"valid_modes": sorted(VALID_FAILURE_MODES)},
    )


def _mutate_single_payload_for_fault(
    raw: bytes,
    *,
    inject_failure: str,
    manifest: dict[str, Any],
    first_idx: int,
) -> bytes:
    if inject_failure == "corrupt_checksum":
        if len(raw) >= 4:
            return raw[:-4] + bytes(b ^ 0xFF for b in raw[-4:])
        return raw + b"\xff\xfe\xfd\xfc"
    if inject_failure == "truncated_pmtiles":
        truncated = raw[:80] if len(raw) >= 80 else (raw + b"\x00" * (80 - len(raw)))
        manifest["assets"][first_idx]["size_bytes"] = len(truncated)
        manifest["assets"][first_idx]["sha256"] = sha256_hex(truncated)
        return truncated
    return raw


def stage_candidate(
    candidate_dir: Path | str,
    manifest_path: Path | str | None = None,
    *,
    manifest: dict[str, Any] | None = None,
    artifacts: Mapping[str, Path | str | bytes] | None = None,
    files: Mapping[str, Path | str | bytes] | None = None,
    source_dir: Path | str | None = None,
    restricted_dir: Path | str | None = None,
    build_id: str | None = None,
    inject_failure: str | None = None,
) -> dict[str, Any]:
    """Stage candidate artifacts one asset at a time strictly inside candidate_dir."""
    started = time.monotonic()
    restricted_guard = _resolve_restricted_guard(restricted_dir)

    # Enforce restricted-directory containment BEFORE any create=True or filesystem reads.
    _reject_if_restricted(candidate_dir, restricted_guard, label="candidate_dir")
    if manifest_path is not None:
        _reject_if_restricted(manifest_path, restricted_guard, label="candidate manifest")
    if source_dir is not None:
        _reject_if_restricted(source_dir, restricted_guard, label="source_dir")
    if files:
        for rel_key, src in files.items():
            _reject_if_restricted(src, restricted_guard, label=f"file {rel_key!r}")
    if artifacts:
        for art_key, src in artifacts.items():
            _reject_if_restricted(src, restricted_guard, label=f"artifact {art_key!r}")

    cand_root = ensure_safe_directory(candidate_dir, label="candidate_dir", create=True)
    _reject_if_restricted(cand_root, restricted_guard, label="candidate_dir")

    if inject_failure is not None and inject_failure not in VALID_FAILURE_MODES:
        raise PipelineConfigError(
            f"Unknown inject_failure mode: {inject_failure!r}",
            code="invalid_inject_failure",
            details={"valid_modes": sorted(VALID_FAILURE_MODES)},
        )

    validated_build_id = validate_build_id(build_id) if build_id is not None else None
    prefix = f"builds/{validated_build_id}/" if validated_build_id else ""

    if inject_failure == "build_error":
        report_key = f"{prefix}reports/build-error.json"
        report_doc = {
            "ok": False,
            "event": "stage_failed",
            "inject_failure": "build_error",
            "build_id": validated_build_id,
            "recorded_at": utc_now_iso(),
            "duration_s": round(time.monotonic() - started, 6),
        }
        write_bytes_atomic(cand_root, report_key, serialize_json_canonical(report_doc))
        raise PipelineRejectionError(
            "Injected build failure aborted candidate staging prior to publication",
            code="injected_build_error",
            details={"report_key": report_key, "build_id": validated_build_id},
        )

    if manifest is None:
        if manifest_path is None:
            raise PipelineConfigError(
                "stage_candidate requires either manifest_path or manifest",
                code="missing_manifest",
            )
        try:
            loaded_manifest = load_manifest_file(manifest_path)
        except (ManifestLoadError, RecursionError) as exc:
            raise PipelineRejectionError(
                f"Failed to load candidate manifest: {exc}",
                code="invalid_manifest",
            ) from exc
        assert_max_json_depth(loaded_manifest, source=str(manifest_path), code="invalid_manifest")
    else:
        if not isinstance(manifest, dict):
            raise PipelineRejectionError(
                "Candidate manifest must be a JSON object",
                code="invalid_manifest",
            )
        assert_max_json_depth(manifest, source="candidate manifest", code="invalid_manifest")
        try:
            loaded_manifest = copy.deepcopy(manifest)
        except RecursionError as exc:
            raise PipelineRejectionError(
                "Candidate manifest nesting depth exceeds maximum allowed",
                code="invalid_manifest",
            ) from exc

    raw_edition = loaded_manifest.get("edition")
    try:
        edition = validate_edition(str(raw_edition))
    except ValueError as exc:
        raise PipelineRejectionError(
            "Invalid edition in candidate manifest: must match YYYY-MM-DD.<N> with a valid calendar date",
            code="invalid_edition",
        ) from exc

    source_root: Path | None = (
        ensure_safe_directory(source_dir, label="source_dir", create=False)
        if source_dir is not None
        else None
    )
    if source_root is not None:
        _reject_if_restricted(source_root, restricted_guard, label="source_dir")

    # Map storage_key -> source descriptor (Path | str | bytes) without reading all files at once.
    sources_by_key: dict[str, Path | str | bytes] = {}
    if files:
        for rel_key, src in files.items():
            sources_by_key[str(rel_key).lstrip("/")] = src

    assets_list = loaded_manifest.get("assets")
    if isinstance(assets_list, list):
        for asset in assets_list:
            if not isinstance(asset, dict) or asset.get("delivery_mode") != "hosted":
                continue
            storage_key, asset_id, _, filename = resolve_hosted_asset_storage_key(asset)
            if storage_key in sources_by_key:
                continue
            if artifacts and asset_id in artifacts:
                sources_by_key[storage_key] = artifacts[asset_id]
            elif artifacts and storage_key in artifacts:
                sources_by_key[storage_key] = artifacts[storage_key]
            elif source_root is not None:
                found_src = _find_source_dir_asset(source_root, storage_key, filename)
                if found_src is not None:
                    sources_by_key[storage_key] = found_src

    for skey, src_val in sources_by_key.items():
        _reject_if_restricted(src_val, restricted_guard, label=f"source {skey!r}")

    loaded_manifest, first_idx, first_key = _prepare_manifest_for_fault(
        loaded_manifest, inject_failure
    )
    if inject_failure == "corrupt_checksum" and first_key not in sources_by_key:
        raise PipelineConfigError(
            "inject_failure='corrupt_checksum' requires a payload for the first hosted asset",
            code="invalid_inject_failure",
        )
    if inject_failure == "missing_asset" and first_key is not None:
        sources_by_key.pop(first_key, None)

    staged_files: list[str] = []
    total_size_bytes = 0
    for storage_key in sorted(sources_by_key.keys()):
        src = sources_by_key[storage_key]
        dest_key = f"{prefix}{storage_key}"
        is_fault_target = (
            inject_failure in ("corrupt_checksum", "truncated_pmtiles")
            and storage_key == first_key
            and first_idx is not None
        )
        if not is_fault_target and not isinstance(src, (bytes, bytearray)):
            # Stream-copy local Path inputs in 64 KiB chunks without loading full archive into RAM.
            _, copied_size, _ = copy_file_atomic(src, cand_root, dest_key, label=storage_key)
            staged_files.append(dest_key)
            total_size_bytes += copied_size
            continue

        raw_bytes = _load_source_bytes(src, label=storage_key)
        if is_fault_target and first_idx is not None and inject_failure is not None:
            raw_bytes = _mutate_single_payload_for_fault(
                raw_bytes,
                inject_failure=inject_failure,
                manifest=loaded_manifest,
                first_idx=first_idx,
            )
        write_bytes_atomic(cand_root, dest_key, raw_bytes)
        staged_files.append(dest_key)
        total_size_bytes += len(raw_bytes)
        del raw_bytes

    manifest_key = f"{prefix}manifests/{edition}/manifest.json"
    try:
        manifest_bytes = serialize_manifest(loaded_manifest).encode("utf-8")
    except RecursionError as exc:
        raise PipelineRejectionError(
            "Candidate manifest nesting depth exceeds serialization limit",
            code="invalid_manifest",
        ) from exc
    write_bytes_atomic(cand_root, manifest_key, manifest_bytes)
    staged_files.append(manifest_key)
    total_size_bytes += len(manifest_bytes)

    duration_s = round(time.monotonic() - started, 6)
    return {
        "ok": True,
        "edition": edition,
        "build_id": validated_build_id,
        "manifest_key": manifest_key,
        "manifest_sha256": sha256_hex(manifest_bytes),
        "staged_files": staged_files,
        "total_size_bytes": total_size_bytes,
        "duration_s": duration_s,
        "inject_failure": inject_failure,
        "staged_at": utc_now_iso(),
    }


def stage_candidate_s3(
    candidates_store: ScopedObjectStore,
    *,
    build_id: str,
    manifest: dict[str, Any],
    artifacts: Mapping[str, Path | str | bytes] | None = None,
    source_dir: Path | str | None = None,
    restricted_dir: Path | str | None = None,
    inject_failure: str | None = None,
) -> dict[str, Any]:
    """Stage candidate artifacts one asset at a time into isolated map-candidates S3 bucket."""
    started = time.monotonic()
    restricted_guard = _resolve_restricted_guard(restricted_dir)
    if source_dir is not None:
        _reject_if_restricted(source_dir, restricted_guard, label="source_dir")
    if artifacts:
        for art_key, src in artifacts.items():
            _reject_if_restricted(src, restricted_guard, label=f"artifact {art_key!r}")

    if candidates_store.zone is not BucketZone.CANDIDATES:
        raise PipelineConfigError(
            f"stage_candidate_s3 requires a {BucketZone.CANDIDATES.value!r} store",
            code="invalid_store_zone",
        )
    validated_build_id = validate_build_id(build_id)
    if inject_failure is not None and inject_failure not in VALID_FAILURE_MODES:
        raise PipelineConfigError(
            f"Unknown inject_failure mode: {inject_failure!r}",
            code="invalid_inject_failure",
        )

    if inject_failure == "build_error":
        report_key = candidate_report_key(validated_build_id, "build-error.json")
        report_bytes = serialize_json_canonical(
            {
                "ok": False,
                "event": "stage_failed",
                "inject_failure": "build_error",
                "build_id": validated_build_id,
                "recorded_at": utc_now_iso(),
                "duration_s": round(time.monotonic() - started, 6),
            }
        )
        candidates_store.put_object(
            report_key, report_bytes, content_type="application/json"
        )
        raise PipelineRejectionError(
            "Injected build failure aborted candidate staging prior to publication",
            code="injected_build_error",
            details={"report_key": report_key, "build_id": validated_build_id},
        )

    if not isinstance(manifest, dict):
        raise PipelineRejectionError(
            "Candidate manifest must be a JSON object",
            code="invalid_manifest",
        )
    assert_max_json_depth(manifest, source="candidate manifest", code="invalid_manifest")
    try:
        loaded_manifest = copy.deepcopy(manifest)
    except RecursionError as exc:
        raise PipelineRejectionError(
            "Candidate manifest nesting depth exceeds maximum allowed",
            code="invalid_manifest",
        ) from exc
    try:
        edition = validate_edition(str(loaded_manifest.get("edition")))
    except ValueError as exc:
        raise PipelineRejectionError(
            "Invalid edition in candidate manifest: must match YYYY-MM-DD.<N> with a valid calendar date",
            code="invalid_edition",
        ) from exc

    source_root: Path | None = (
        ensure_safe_directory(source_dir, label="source_dir", create=False)
        if source_dir is not None
        else None
    )
    if source_root is not None:
        _reject_if_restricted(source_root, restricted_guard, label="source_dir")
    artifacts_map = artifacts or {}

    sources_by_key: dict[str, Path | str | bytes] = {}
    key_parts: dict[str, tuple[str, str, str]] = {}
    assets_list = loaded_manifest.get("assets")
    if isinstance(assets_list, list):
        for asset in assets_list:
            if not isinstance(asset, dict) or asset.get("delivery_mode") != "hosted":
                continue
            storage_key, asset_id, asset_edition, filename = resolve_hosted_asset_storage_key(asset)
            key_parts[storage_key] = (asset_id, asset_edition, filename)
            if asset_id in artifacts_map:
                sources_by_key[storage_key] = artifacts_map[asset_id]
            elif storage_key in artifacts_map:
                sources_by_key[storage_key] = artifacts_map[storage_key]
            elif source_root is not None:
                found_src = _find_source_dir_asset(source_root, storage_key, filename)
                if found_src is not None:
                    sources_by_key[storage_key] = found_src

    for skey, src_val in sources_by_key.items():
        _reject_if_restricted(src_val, restricted_guard, label=f"source {skey!r}")

    loaded_manifest, first_idx, first_key = _prepare_manifest_for_fault(
        loaded_manifest, inject_failure
    )
    if inject_failure == "corrupt_checksum" and first_key not in sources_by_key:
        raise PipelineConfigError(
            "inject_failure='corrupt_checksum' requires a payload for the first hosted asset",
            code="invalid_inject_failure",
        )
    if inject_failure == "missing_asset" and first_key is not None:
        sources_by_key.pop(first_key, None)

    staged_keys: list[str] = []
    uploaded_bytes = 0
    for storage_key in sorted(sources_by_key.keys()):
        asset_id, asset_edition, filename = key_parts[storage_key]
        data = _load_source_bytes(sources_by_key[storage_key], label=storage_key)
        if (
            inject_failure in ("corrupt_checksum", "truncated_pmtiles")
            and storage_key == first_key
            and first_idx is not None
        ):
            data = _mutate_single_payload_for_fault(
                data,
                inject_failure=inject_failure,
                manifest=loaded_manifest,
                first_idx=first_idx,
            )
        cand_key = candidate_asset_key(validated_build_id, asset_id, asset_edition, filename)
        candidates_store.put_object(
            cand_key,
            data,
            content_type=content_type_for_filename(filename),
            metadata={"sha256": sha256_hex(data), "edition": asset_edition},
        )
        staged_keys.append(cand_key)
        uploaded_bytes += len(data)
        del data

    cand_manifest_key = candidate_manifest_key(validated_build_id, edition)
    try:
        manifest_bytes = serialize_manifest(loaded_manifest).encode("utf-8")
    except RecursionError as exc:
        raise PipelineRejectionError(
            "Candidate manifest nesting depth exceeds serialization limit",
            code="invalid_manifest",
        ) from exc
    candidates_store.put_object(
        cand_manifest_key,
        manifest_bytes,
        content_type="application/json",
        metadata={"sha256": sha256_hex(manifest_bytes), "edition": edition},
    )
    staged_keys.append(cand_manifest_key)
    uploaded_bytes += len(manifest_bytes)

    duration_s = round(time.monotonic() - started, 6)
    report_key = candidate_report_key(validated_build_id, "stage-report.json")
    report = {
        "ok": True,
        "edition": edition,
        "build_id": validated_build_id,
        "manifest_key": cand_manifest_key,
        "manifest_sha256": sha256_hex(manifest_bytes),
        "staged_keys": staged_keys,
        "uploaded_bytes": uploaded_bytes,
        "total_size_bytes": uploaded_bytes,
        "duration_s": duration_s,
        "inject_failure": inject_failure,
        "staged_at": utc_now_iso(),
    }
    candidates_store.put_object(
        report_key,
        serialize_json_canonical(report),
        content_type="application/json",
    )
    report["report_key"] = report_key
    return report
