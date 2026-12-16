"""Safe edition retention cleanup with shared-asset protection and candidate expiry."""

from __future__ import annotations

import os
import stat
import time
from collections.abc import Iterable, Mapping
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from maps.manifest import ManifestLoadError, parse_json_strict
from maps.pipeline.config import (
    DEFAULT_CANDIDATE_EXPIRY_DAYS,
    DEFAULT_RETAIN_EDITIONS,
    DEFAULT_TMP_EXPIRY_DAYS,
    parse_positive_int,
)
from maps.pipeline.errors import PipelineConfigError, PipelineRejectionError
from maps.pipeline.io import (
    assert_max_json_depth,
    ensure_safe_directory,
    iter_all_objects,
    parse_timestamp_utc,
    path_is_inside_directory,
    read_bytes_safe,
    read_current_pointer_local,
    read_current_pointer_s3,
    reject_if_restricted_path,
    resolve_hosted_asset_storage_key,
    resolve_restricted_dir_guard,
    safe_join_relative,
)
from maps.storage.errors import ObjectNotFoundError, StorageError
from maps.storage.keys import (
    BucketZone,
    published_current_pointer_key,
    published_history_key,
    published_manifest_key,
    validate_edition,
)
from maps.storage.policy import PrincipalRole
from maps.storage.store import (
    RetentionPolicy,
    ScopedObjectStore,
    edition_sort_key,
    select_prunable_editions,
)


def _pinned_editions_from_pointer(
    current_doc: Mapping[str, Any] | None,
) -> tuple[str | None, set[str]]:
    if not current_doc:
        return None, set()
    active: str | None = None
    pinned: set[str] = set()
    for field_name in ("edition", "previous_edition", "rollback_edition"):
        raw = current_doc.get(field_name)
        if isinstance(raw, str) and raw.strip():
            ed = validate_edition(raw.strip())
            pinned.add(ed)
            if field_name == "edition":
                active = ed
    return active, pinned


def _extract_referenced_asset_keys(
    manifest: Mapping[str, Any],
    *,
    source: str = "retained manifest",
    expected_edition: str | None = None,
    allow_legacy_edition_stub: bool = False,
) -> set[str]:
    refs: set[str] = set()
    if "assets" not in manifest:
        if (
            allow_legacy_edition_stub
            and expected_edition is not None
            and set(manifest.keys()) == {"edition"}
            and manifest.get("edition") == expected_edition
        ):
            return refs
        raise PipelineRejectionError(
            f"Refusing retention cleanup: {source!r} is missing a valid 'assets' list",
            code="unreadable_retained_manifest",
        )
    assets = manifest.get("assets")
    if not isinstance(assets, list):
        raise PipelineRejectionError(
            f"Refusing retention cleanup: {source!r} has non-list 'assets' field",
            code="unreadable_retained_manifest",
        )
    for idx, asset in enumerate(assets):
        if not isinstance(asset, Mapping):
            raise PipelineRejectionError(
                f"Refusing retention cleanup: {source!r} assets[{idx}] is not a JSON object",
                code="unreadable_retained_manifest",
            )
        if asset.get("delivery_mode") == "direct":
            continue
        try:
            key, _, _, _ = resolve_hosted_asset_storage_key(asset)
        except PipelineRejectionError as exc:
            raise PipelineRejectionError(
                f"Refusing retention cleanup: {source!r} assets[{idx}] has unresolvable storage key ({exc.reason})",
                code="unreadable_retained_manifest",
            ) from exc
        refs.add(key)
    return refs


def _prune_empty_parents(path: Path, stop_root: Path) -> None:
    cur = path
    while cur != stop_root and cur.is_relative_to(stop_root):
        try:
            cur.rmdir()
        except OSError:
            break
        cur = cur.parent


def _compute_prunable(
    all_editions: set[str],
    active_edition: str | None,
    policy: RetentionPolicy,
) -> tuple[list[str], list[str]]:
    if not all_editions:
        return [], []
    if active_edition is not None:
        prunable = select_prunable_editions(all_editions, active_edition, policy)
    else:
        ordered = sorted(all_editions, key=edition_sort_key)
        newest_keep = set(ordered[-policy.min_published_editions :])
        keep = newest_keep | set(policy.protected_editions)
        prunable = [ed for ed in ordered if ed not in keep]
    retained = sorted(all_editions - set(prunable), key=edition_sort_key)
    return prunable, retained


def apply_retention(
    published_dir: Path | str,
    *,
    candidate_dir: Path | str | None = None,
    retain: int = DEFAULT_RETAIN_EDITIONS,
    protected_editions: Iterable[str] = (),
    candidate_expiry_days: int = DEFAULT_CANDIDATE_EXPIRY_DAYS,
    tmp_expiry_days: int = DEFAULT_TMP_EXPIRY_DAYS,
    dry_run: bool = False,
    now_dt: datetime | None = None,
    restricted_dir: Path | str | None = None,
) -> dict[str, Any]:
    """Prune expired unreferenced local editions & stale candidates while protecting active/rollback editions."""
    started = time.monotonic()
    retain_count = parse_positive_int(retain, "retain", minimum=1)
    cand_days = parse_positive_int(candidate_expiry_days, "candidate_expiry_days", minimum=1)
    tmp_days = parse_positive_int(tmp_expiry_days, "tmp_expiry_days", minimum=1)
    now = now_dt.astimezone(timezone.utc) if now_dt is not None else datetime.now(timezone.utc)

    # Enforce restricted-directory boundary BEFORE any stat/read/delete on published_dir or candidate_dir.
    restricted_guard = resolve_restricted_dir_guard(restricted_dir)
    reject_if_restricted_path(published_dir, restricted_guard, label="published_dir")
    reject_if_restricted_path(candidate_dir, restricted_guard, label="candidate_dir")

    pub_root = ensure_safe_directory(published_dir, label="published_dir", create=False)
    reject_if_restricted_path(pub_root, restricted_guard, label="published_dir")
    cand_root = (
        ensure_safe_directory(candidate_dir, label="candidate_dir", create=False)
        if candidate_dir is not None and Path(candidate_dir).exists()
        else None
    )
    if cand_root is not None:
        reject_if_restricted_path(cand_root, restricted_guard, label="candidate_dir")

    current_doc = read_current_pointer_local(pub_root)
    active_edition, pointer_pinned = _pinned_editions_from_pointer(current_doc)

    extra_protected: set[str] = set()
    for ed in protected_editions:
        try:
            extra_protected.add(validate_edition(str(ed)))
        except ValueError as exc:
            raise PipelineConfigError(
                f"Invalid protected edition {ed!r}: {exc}",
                code="invalid_edition",
            ) from exc

    all_protected = frozenset(pointer_pinned | extra_protected)
    policy = RetentionPolicy(
        candidate_expiry_days=cand_days,
        tmp_expiry_days=tmp_days,
        min_published_editions=retain_count,
        protected_editions=all_protected,
    )

    # Discover all published editions and asset keys safely without following symlinks.
    all_editions: set[str] = set()
    history_editions: set[str] = set()
    editions_asset_keys: dict[str, list[str]] = {}

    manifests_dir = pub_root / "manifests"
    if manifests_dir.is_dir() and not manifests_dir.is_symlink():
        for entry in sorted(manifests_dir.iterdir(), key=lambda p: p.name):
            if entry.is_symlink() or entry.name.startswith("."):
                continue
            if entry.is_dir() and entry.name == "history":
                for hfile in sorted(entry.iterdir(), key=lambda p: p.name):
                    if hfile.is_symlink() or not hfile.is_file() or not hfile.name.endswith(".json"):
                        continue
                    try:
                        h_ed = validate_edition(hfile.name[:-5])
                        all_editions.add(h_ed)
                        history_editions.add(h_ed)
                    except ValueError:
                        continue
            elif entry.is_dir():
                try:
                    all_editions.add(validate_edition(entry.name))
                except ValueError:
                    continue

    editions_dir = pub_root / "editions"
    if editions_dir.is_dir() and not editions_dir.is_symlink():
        for asset_dir in sorted(editions_dir.iterdir(), key=lambda p: p.name):
            if asset_dir.is_symlink() or not asset_dir.is_dir() or asset_dir.name.startswith("."):
                continue
            for ed_dir in sorted(asset_dir.iterdir(), key=lambda p: p.name):
                if ed_dir.is_symlink() or not ed_dir.is_dir() or ed_dir.name.startswith("."):
                    continue
                try:
                    ed = validate_edition(ed_dir.name)
                except ValueError:
                    continue
                all_editions.add(ed)
                for fpath in sorted(ed_dir.iterdir(), key=lambda p: p.name):
                    if fpath.is_symlink() or not fpath.is_file() or fpath.name.startswith("."):
                        continue
                    rel_key = f"editions/{asset_dir.name}/{ed}/{fpath.name}"
                    editions_asset_keys.setdefault(ed, []).append(rel_key)

    is_v1_pointer = isinstance(current_doc, Mapping) and (
        "schema_version" in current_doc or "manifest_sha256" in current_doc
    )
    if active_edition is not None and is_v1_pointer:
        all_editions.add(active_edition)

    prunable_editions, retained_editions = _compute_prunable(
        all_editions, active_edition, policy
    )

    # Build the complete set of protected asset keys across EVERY retained manifest.
    # Fail closed before deleting any object if any retained manifest is structurally corrupt
    # or an active V1 / verified retained manifest was externally deleted.
    protected_asset_keys: set[str] = set()
    parsed_retained: list[tuple[str, str, Mapping[str, Any]]] = []
    for ret_ed in retained_editions:
        protected_asset_keys.update(editions_asset_keys.get(ret_ed, ()))
        m_key = published_manifest_key(ret_ed)
        try:
            raw_m = read_bytes_safe(pub_root, m_key)
        except FileNotFoundError as exc:
            ver_path = pub_root / "manifests" / ret_ed / "verification.json"
            has_verification = ret_ed in history_editions or (
                ver_path.is_file() and not ver_path.is_symlink()
            )
            if (ret_ed == active_edition and is_v1_pointer) or has_verification:
                raise PipelineRejectionError(
                    f"Refusing retention cleanup: retained manifest {m_key!r} is missing",
                    code="unreadable_retained_manifest",
                ) from exc
            continue
        try:
            parsed_m = parse_json_strict(raw_m.decode("utf-8"), source=m_key)
        except (UnicodeDecodeError, ManifestLoadError, RecursionError) as exc:
            raise PipelineRejectionError(
                f"Refusing retention cleanup: retained manifest {m_key!r} is unreadable ({exc})",
                code="unreadable_retained_manifest",
            ) from exc
        assert_max_json_depth(parsed_m, source=m_key, code="unreadable_retained_manifest")
        if not isinstance(parsed_m, Mapping):
            raise PipelineRejectionError(
                f"Refusing retention cleanup: retained manifest {m_key!r} root must be a JSON object",
                code="unreadable_retained_manifest",
            )
        parsed_retained.append((ret_ed, m_key, parsed_m))
    any_v1_manifest = any(
        ("assets" in m_doc or "schema_version" in m_doc) for _, _, m_doc in parsed_retained
    )
    if not is_v1_pointer and not any_v1_manifest:
        for old_ed in prunable_editions:
            old_mkey = published_manifest_key(old_ed)
            try:
                raw_old = read_bytes_safe(pub_root, old_mkey)
                parsed_old = parse_json_strict(raw_old.decode("utf-8"), source=old_mkey)
                assert_max_json_depth(parsed_old, source=old_mkey, code="unreadable_retained_manifest")
            except (
                FileNotFoundError,
                UnicodeDecodeError,
                ManifestLoadError,
                RecursionError,
                PipelineRejectionError,
            ):
                continue
            if isinstance(parsed_old, Mapping) and (
                "assets" in parsed_old or "schema_version" in parsed_old
            ):
                any_v1_manifest = True
                break
    allow_legacy_stub = (not is_v1_pointer) and (not any_v1_manifest)
    for ret_ed, m_key, parsed_m in parsed_retained:
        protected_asset_keys.update(
            _extract_referenced_asset_keys(
                parsed_m,
                source=m_key,
                expected_edition=ret_ed,
                allow_legacy_edition_stub=allow_legacy_stub,
            )
        )

    deleted_published_keys: list[str] = []
    skipped_shared_assets: list[str] = []
    bytes_reclaimed = 0

    for old_ed in prunable_editions:
        # 1. Prune unreferenced asset files under editions/<asset_id>/<old_ed>/...
        for rel_key in sorted(editions_asset_keys.get(old_ed, ())):
            if rel_key in protected_asset_keys:
                skipped_shared_assets.append(rel_key)
                continue
            target = safe_join_relative(pub_root, rel_key)
            try:
                st = os.lstat(target)
            except FileNotFoundError:
                continue
            if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
                continue
            if not dry_run:
                target.unlink()
                _prune_empty_parents(target.parent, pub_root)
            deleted_published_keys.append(rel_key)
            bytes_reclaimed += st.st_size

        # 2. Prune edition manifest, verification.json, and history/<old_ed>.json (NEVER current.json!).
        meta_keys = (
            published_manifest_key(old_ed),
            f"manifests/{old_ed}/verification.json",
            published_history_key(old_ed),
        )
        for mkey in meta_keys:
            if mkey == published_current_pointer_key():
                continue
            target = safe_join_relative(pub_root, mkey)
            try:
                st = os.lstat(target)
            except FileNotFoundError:
                continue
            if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
                continue
            if not dry_run:
                target.unlink()
                _prune_empty_parents(target.parent, pub_root)
            deleted_published_keys.append(mkey)
            bytes_reclaimed += st.st_size

    # 3. Clean expired candidate files (builds/ > 14d, tmp/ > 3d, plus stale pruned flat editions).
    deleted_candidate_keys: list[str] = []
    if cand_root is not None:
        builds_cutoff = now - timedelta(days=cand_days)
        tmp_cutoff = now - timedelta(days=tmp_days)
        prunable_set = set(prunable_editions)

        for dirpath, dirnames, filenames in os.walk(cand_root, topdown=True, followlinks=False):
            cur_dir = Path(dirpath)
            if cur_dir.is_symlink() or (
                restricted_guard is not None and path_is_inside_directory(cur_dir, restricted_guard)
            ):
                dirnames[:] = []
                continue
            if restricted_guard is not None:
                dirnames[:] = [
                    d
                    for d in sorted(dirnames)
                    if not path_is_inside_directory(cur_dir / d, restricted_guard)
                ]
            else:
                dirnames[:] = sorted(dirnames)
            for fname in sorted(filenames):
                if fname.startswith("."):
                    continue
                fpath = cur_dir / fname
                if restricted_guard is not None and path_is_inside_directory(fpath, restricted_guard):
                    continue
                try:
                    st = os.lstat(fpath)
                except OSError:
                    continue
                if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
                    continue
                rel = fpath.relative_to(cand_root).as_posix()
                parts = rel.split("/")
                mtime = datetime.fromtimestamp(st.st_mtime, tz=timezone.utc)

                should_delete = False
                if parts[0] == "builds" and mtime < builds_cutoff:
                    should_delete = True
                elif parts[0] == "tmp" and mtime < tmp_cutoff:
                    should_delete = True
                elif parts[0] == "editions" and len(parts) >= 3:
                    if parts[2] in prunable_set or mtime < builds_cutoff:
                        should_delete = True
                elif parts[0] == "manifests" and len(parts) >= 2:
                    if parts[1] in prunable_set or mtime < builds_cutoff:
                        should_delete = True

                if should_delete:
                    if not dry_run:
                        fpath.unlink()
                        _prune_empty_parents(fpath.parent, cand_root)
                    deleted_candidate_keys.append(rel)
                    bytes_reclaimed += st.st_size

    duration_s = round(time.monotonic() - started, 6)
    return {
        "ok": True,
        "dry_run": bool(dry_run),
        "active_edition": active_edition,
        "retain": retain_count,
        "retained_editions": retained_editions,
        "protected_editions": sorted(policy.protected_editions, key=edition_sort_key),
        "prunable_editions": prunable_editions,
        "deleted_published_keys": sorted(deleted_published_keys),
        "skipped_shared_assets": sorted(skipped_shared_assets),
        "deleted_candidate_keys": sorted(deleted_candidate_keys),
        "bytes_reclaimed": bytes_reclaimed,
        "duration_s": duration_s,
    }


cleanup_editions = apply_retention


def apply_retention_s3(
    published_store: ScopedObjectStore,
    *,
    candidates_store: ScopedObjectStore | None = None,
    retain: int = DEFAULT_RETAIN_EDITIONS,
    protected_editions: Iterable[str] = (),
    candidate_expiry_days: int = DEFAULT_CANDIDATE_EXPIRY_DAYS,
    tmp_expiry_days: int = DEFAULT_TMP_EXPIRY_DAYS,
    dry_run: bool = False,
    now_dt: datetime | None = None,
) -> dict[str, Any]:
    """Prune expired unreferenced S3 published editions & candidate builds/tmp with shared-asset safety."""
    started = time.monotonic()
    if published_store.zone is not BucketZone.PUBLISHED:
        raise PipelineConfigError(
            f"apply_retention_s3 requires a {BucketZone.PUBLISHED.value!r} store",
            code="invalid_store_zone",
        )
    if (
        not dry_run
        and published_store.role is PrincipalRole.BUILDER
        and not published_store.allow_retention_delete
    ):
        raise PipelineRejectionError(
            "Retention delete on map-published requires ScopedObjectStore(allow_retention_delete=True)",
            code="retention_delete_not_enabled",
        )

    retain_count = parse_positive_int(retain, "retain", minimum=1)
    cand_days = parse_positive_int(candidate_expiry_days, "candidate_expiry_days", minimum=1)
    tmp_days = parse_positive_int(tmp_expiry_days, "tmp_expiry_days", minimum=1)
    now = now_dt.astimezone(timezone.utc) if now_dt is not None else datetime.now(timezone.utc)

    current_doc, _ = read_current_pointer_s3(published_store)
    active_edition, pointer_pinned = _pinned_editions_from_pointer(current_doc)

    extra_protected: set[str] = set()
    for ed in protected_editions:
        try:
            extra_protected.add(validate_edition(str(ed)))
        except ValueError as exc:
            raise PipelineConfigError(
                f"Invalid protected edition {ed!r}: {exc}",
                code="invalid_edition",
            ) from exc

    policy = RetentionPolicy(
        candidate_expiry_days=cand_days,
        tmp_expiry_days=tmp_days,
        min_published_editions=retain_count,
        protected_editions=frozenset(pointer_pinned | extra_protected),
    )

    all_editions: set[str] = set()
    history_editions: set[str] = set()
    editions_asset_objects: dict[str, list[tuple[str, int]]] = {}
    editions_meta_objects: dict[str, list[tuple[str, int]]] = {}

    for obj in iter_all_objects(published_store, "manifests/"):
        key = obj.key
        if key == published_current_pointer_key():
            continue
        parts = key.split("/")
        if len(parts) == 3 and parts[2] == "manifest.json":
            try:
                ed = validate_edition(parts[1])
                all_editions.add(ed)
                editions_meta_objects.setdefault(ed, []).append((key, obj.size))
            except ValueError:
                continue
        elif len(parts) == 3 and parts[1] == "history" and parts[2].endswith(".json"):
            try:
                ed = validate_edition(parts[2][:-5])
                all_editions.add(ed)
                history_editions.add(ed)
                editions_meta_objects.setdefault(ed, []).append((key, obj.size))
            except ValueError:
                continue

    for obj in iter_all_objects(published_store, "editions/"):
        parts = obj.key.split("/")
        if len(parts) == 4:
            try:
                ed = validate_edition(parts[2])
                all_editions.add(ed)
                editions_asset_objects.setdefault(ed, []).append((obj.key, obj.size))
            except ValueError:
                continue

    is_v1_pointer = isinstance(current_doc, Mapping) and (
        "schema_version" in current_doc or "manifest_sha256" in current_doc
    )
    if active_edition is not None and is_v1_pointer:
        all_editions.add(active_edition)

    prunable_editions, retained_editions = _compute_prunable(
        all_editions, active_edition, policy
    )

    # Parse every retained manifest to protect shared assets referenced across editions.
    # Fail closed before deleting any S3 object if any retained manifest is structurally corrupt
    # or an active V1 / verified retained manifest was externally deleted.
    protected_asset_keys: set[str] = set()
    for ret_ed in retained_editions:
        for key, _sz in editions_asset_objects.get(ret_ed, ()):
            protected_asset_keys.add(key)
        m_key = published_manifest_key(ret_ed)
        try:
            resp = published_store.get_object(m_key)
        except ObjectNotFoundError as exc:
            if (ret_ed == active_edition and is_v1_pointer) or (ret_ed in history_editions):
                raise PipelineRejectionError(
                    f"Refusing retention cleanup: retained manifest {m_key!r} is missing",
                    code="unreadable_retained_manifest",
                ) from exc
            continue
        try:
            parsed_m = parse_json_strict(resp.body.decode("utf-8"), source=m_key)
        except (UnicodeDecodeError, ManifestLoadError, RecursionError) as exc:
            raise PipelineRejectionError(
                f"Refusing retention cleanup: retained manifest {m_key!r} is unreadable ({exc})",
                code="unreadable_retained_manifest",
            ) from exc
        assert_max_json_depth(parsed_m, source=m_key, code="unreadable_retained_manifest")
        if not isinstance(parsed_m, Mapping):
            raise PipelineRejectionError(
                f"Refusing retention cleanup: retained manifest {m_key!r} root must be a JSON object",
                code="unreadable_retained_manifest",
            )
        protected_asset_keys.update(_extract_referenced_asset_keys(parsed_m, source=m_key))

    deleted_published_keys: list[str] = []
    skipped_shared_assets: list[str] = []
    bytes_reclaimed = 0

    for old_ed in prunable_editions:
        for key, size in sorted(editions_asset_objects.get(old_ed, ())):
            if key in protected_asset_keys:
                skipped_shared_assets.append(key)
                continue
            if not dry_run:
                try:
                    published_store.delete_object(key)
                except StorageError as exc:
                    raise PipelineRejectionError(str(exc), code="retention_delete_failed") from exc
            deleted_published_keys.append(key)
            bytes_reclaimed += size

        for mkey, size in sorted(editions_meta_objects.get(old_ed, ())):
            if mkey == published_current_pointer_key():
                continue
            if not dry_run:
                try:
                    published_store.delete_object(mkey)
                except StorageError as exc:
                    raise PipelineRejectionError(str(exc), code="retention_delete_failed") from exc
            deleted_published_keys.append(mkey)
            bytes_reclaimed += size

    deleted_candidate_keys: list[str] = []
    if candidates_store is not None:
        if candidates_store.zone is not BucketZone.CANDIDATES:
            raise PipelineConfigError(
                f"candidates_store must target {BucketZone.CANDIDATES.value!r}",
                code="invalid_store_zone",
            )
        builds_cutoff = now - timedelta(days=cand_days)
        tmp_cutoff = now - timedelta(days=tmp_days)

        for prefix, cutoff in (("builds/", builds_cutoff), ("tmp/", tmp_cutoff)):
            for obj in iter_all_objects(candidates_store, prefix):
                ts = parse_timestamp_utc(obj.last_modified)
                if ts is not None and ts < cutoff:
                    if not dry_run:
                        candidates_store.delete_object(obj.key)
                    deleted_candidate_keys.append(obj.key)
                    bytes_reclaimed += obj.size

    duration_s = round(time.monotonic() - started, 6)
    return {
        "ok": True,
        "dry_run": bool(dry_run),
        "active_edition": active_edition,
        "retain": retain_count,
        "retained_editions": retained_editions,
        "protected_editions": sorted(policy.protected_editions, key=edition_sort_key),
        "prunable_editions": prunable_editions,
        "deleted_published_keys": sorted(deleted_published_keys),
        "skipped_shared_assets": sorted(skipped_shared_assets),
        "deleted_candidate_keys": sorted(deleted_candidate_keys),
        "bytes_reclaimed": bytes_reclaimed,
        "duration_s": duration_s,
    }
