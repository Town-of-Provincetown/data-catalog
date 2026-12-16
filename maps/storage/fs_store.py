"""Local filesystem ObjectStore backend with symlink defense and atomic writes."""

from __future__ import annotations

import errno
import json
import os
import secrets
import threading
from collections.abc import Iterator, Mapping
from datetime import datetime, timezone
from email.utils import format_datetime
from pathlib import Path

from maps.storage.errors import (
    NotModifiedError,
    ObjectNotFoundError,
    PreconditionFailedError,
    RangeNotSatisfiableError,
    StorageError,
    StoragePermissionError,
    StorageRequestError,
)
from maps.storage.keys import BucketZone, content_type_for_filename
from maps.storage.sigv4 import sha256_hex
from maps.storage.store import (
    ByteStream,
    ListObjectsResult,
    ObjectMetadata,
    ObjectResponse,
    if_match_matches,
    if_none_match_matches,
    normalize_strong_etag,
)

_META_DIR_NAME = "._meta"
_O_NOFOLLOW = getattr(os, "O_NOFOLLOW", 0)


def _http_now() -> str:
    return format_datetime(datetime.now(timezone.utc), usegmt=True)


def _validate_fs_key(key: str) -> list[str]:
    if not isinstance(key, str) or not key:
        raise ValueError("Object key must be a non-empty string")
    if key.startswith("/") or key.endswith("/") or "//" in key:
        raise ValueError(f"Invalid slashes in object key: {key!r}")
    if any(ch in key for ch in ("\\", "%", "\x00")):
        raise ValueError(f"Unsafe characters in object key: {key!r}")
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in key):
        raise ValueError(f"Control characters in object key: {key!r}")
    parts = key.split("/")
    for part in parts:
        if not part or part in (".", "..") or ".." in part or part.startswith("."):
            raise ValueError(f"Traversal or hidden path segment rejected: {key!r}")
    return parts


class FilesystemObjectStore:
    """Thread-safe filesystem ObjectStore with strict containment and O_NOFOLLOW protection."""

    def __init__(self, root: Path | str, *, zone: BucketZone) -> None:
        if not isinstance(zone, BucketZone):
            raise ValueError(f"Invalid bucket zone: {zone!r}")
        raw_root = Path(root)
        if raw_root.is_symlink():
            raise StoragePermissionError(
                "FilesystemObjectStore root must not be a symlink",
                code="AccessDenied",
                status=403,
            )
        raw_root.mkdir(parents=True, exist_ok=True)
        self._root = raw_root.resolve()
        self._meta_root = self._root / _META_DIR_NAME
        if self._meta_root.is_symlink():
            raise StoragePermissionError(
                "FilesystemObjectStore metadata directory must not be a symlink",
                code="AccessDenied",
                status=403,
            )
        self._meta_root.mkdir(parents=True, exist_ok=True)
        self._zone = zone
        self._lock = threading.RLock()
        self._bytes_read = 0
        self._bytes_written = 0
        self._range_reads = 0
        self._full_reads = 0

    @property
    def root(self) -> Path:
        return self._root

    @property
    def zone(self) -> BucketZone:
        return self._zone

    @property
    def bytes_read(self) -> int:
        with self._lock:
            return self._bytes_read

    @property
    def bytes_written(self) -> int:
        with self._lock:
            return self._bytes_written

    @property
    def range_reads(self) -> int:
        with self._lock:
            return self._range_reads

    @property
    def full_reads(self) -> int:
        with self._lock:
            return self._full_reads

    def _assert_no_symlinks(self, base: Path, parts: list[str]) -> Path:
        current = base
        for part in parts:
            current = current / part
            if current.is_symlink():
                raise StoragePermissionError(
                    "Symlink component rejected inside object store",
                    code="AccessDenied",
                    status=403,
                )
        resolved = current.resolve(strict=False)
        if not resolved.is_relative_to(base):
            raise StoragePermissionError(
                "Resolved path escapes object store root",
                code="AccessDenied",
                status=403,
            )
        return current

    def _resolve_paths(self, key: str) -> tuple[Path, Path]:
        parts = _validate_fs_key(key)
        data_path = self._assert_no_symlinks(self._root, parts)
        meta_parts = parts[:-1] + [f"{parts[-1]}.meta.json"]
        meta_path = self._assert_no_symlinks(self._meta_root, meta_parts)
        return data_path, meta_path

    def _open_readonly_nofollow(self, path: Path):
        try:
            fd = os.open(path, os.O_RDONLY | _O_NOFOLLOW)
        except FileNotFoundError as exc:
            raise ObjectNotFoundError(
                f"Object not found", code="NoSuchKey", status=404
            ) from exc
        except OSError as exc:
            if exc.errno == errno.ELOOP:
                raise StoragePermissionError(
                    "Symlink object rejected", code="AccessDenied", status=403
                ) from exc
            if exc.errno == errno.EISDIR:
                raise ObjectNotFoundError(
                    "Object path is a directory", code="NoSuchKey", status=404
                ) from exc
            raise StorageError(f"Failed to open object: {exc}") from exc
        return os.fdopen(fd, "rb")

    def _assert_no_path_type_collision(self, base: Path, parts: list[str], key: str) -> None:
        current = base
        for part in parts[:-1]:
            current = current / part
            if current.exists() and not current.is_dir():
                raise StorageRequestError(
                    f"Key prefix collides with existing object: {key!r}",
                    code="InvalidRequest",
                    status=409,
                )
        leaf = current / parts[-1]
        if leaf.is_dir():
            raise StorageRequestError(
                f"Key collides with existing directory prefix: {key!r}",
                code="InvalidRequest",
                status=409,
            )

    def _atomic_write_bytes(self, dest: Path, data: bytes) -> None:
        try:
            dest.parent.mkdir(parents=True, exist_ok=True)
        except (FileExistsError, IsADirectoryError, NotADirectoryError) as exc:
            raise StorageRequestError(
                "Object key collides with existing file or directory prefix",
                code="InvalidRequest",
                status=409,
            ) from exc
        # Re-verify parent chain has no symlinks after mkdir.
        base = self._meta_root if dest.is_relative_to(self._meta_root) else self._root
        rel_parent = dest.parent.relative_to(base)
        if rel_parent.parts:
            self._assert_no_symlinks(base, list(rel_parent.parts))

        tmp_name = f".tmp.{os.getpid()}.{secrets.token_hex(8)}"
        tmp_path = dest.parent / tmp_name
        flags = os.O_CREAT | os.O_EXCL | os.O_WRONLY | _O_NOFOLLOW
        fd = os.open(tmp_path, flags, 0o600)
        try:
            with os.fdopen(fd, "wb") as handle:
                handle.write(data)
                handle.flush()
            if dest.is_symlink():
                raise StoragePermissionError(
                    "Refusing to overwrite symlink destination",
                    code="AccessDenied",
                    status=403,
                )
            if dest.is_dir():
                raise StorageRequestError(
                    "Object key collides with existing directory prefix",
                    code="InvalidRequest",
                    status=409,
                )
            try:
                os.replace(tmp_path, dest)
            except (IsADirectoryError, NotADirectoryError) as exc:
                raise StorageRequestError(
                    "Object key collides with existing directory or file prefix",
                    code="InvalidRequest",
                    status=409,
                ) from exc
        except Exception:
            try:
                tmp_path.unlink(missing_ok=True)
            except OSError:
                pass
            raise

    def _read_metadata_locked(self, key: str, data_path: Path, meta_path: Path) -> ObjectMetadata:
        if data_path.is_symlink():
            raise StoragePermissionError(
                "Symlink object rejected", code="AccessDenied", status=403
            )
        if not data_path.is_file():
            raise ObjectNotFoundError(f"Object not found: {key!r}", code="NoSuchKey", status=404)

        stat = data_path.stat()
        if meta_path.is_symlink():
            raise StoragePermissionError(
                "Symlink metadata rejected", code="AccessDenied", status=403
            )
        if meta_path.is_file():
            with self._open_readonly_nofollow(meta_path) as fh:
                raw = json.loads(fh.read().decode("utf-8"))
            return ObjectMetadata(
                key=key,
                size=stat.st_size,
                etag=normalize_strong_etag(raw.get("etag")),
                content_type=str(raw.get("content_type", "application/octet-stream")),
                last_modified=str(raw.get("last_modified", "")),
                metadata=dict(raw.get("metadata", {})),
            )

        # Fallback if a file exists without sidecar metadata.
        hasher = hashlib_sha256_file(self._open_readonly_nofollow(data_path))
        last_mod = format_datetime(
            datetime.fromtimestamp(stat.st_mtime, tz=timezone.utc), usegmt=True
        )
        return ObjectMetadata(
            key=key,
            size=stat.st_size,
            etag=normalize_strong_etag(hasher),
            content_type=content_type_for_filename(data_path.name),
            last_modified=last_mod,
            metadata={"sha256": hasher},
        )

    def head_object(self, key: str) -> ObjectMetadata:
        with self._lock:
            data_path, meta_path = self._resolve_paths(key)
            return self._read_metadata_locked(key, data_path, meta_path)

    def get_object(
        self,
        key: str,
        *,
        byte_range: tuple[int, int] | None = None,
        if_none_match: str | None = None,
    ) -> ObjectResponse:
        if byte_range is not None:
            start, end = byte_range
            stream = self.open_range(key, start, end, if_none_match=if_none_match)
        else:
            stream = self.open_full(key, if_none_match=if_none_match)
        body = stream.read_all()
        return ObjectResponse(
            metadata=stream.metadata,
            body=body,
            status=stream.status,
            content_range=stream.content_range,
            total_size=stream.total_size,
        )

    def open_range(
        self,
        key: str,
        start: int,
        end: int,
        *,
        chunk_size: int = 65536,
        if_none_match: str | None = None,
    ) -> ByteStream:
        if start < 0 or end < start:
            raise ValueError(f"Invalid byte range ({start}, {end})")
        if chunk_size <= 0:
            raise ValueError(f"chunk_size must be positive: {chunk_size!r}")

        with self._lock:
            data_path, meta_path = self._resolve_paths(key)
            meta = self._read_metadata_locked(key, data_path, meta_path)
            if if_none_match_matches(if_none_match, meta.etag):
                raise NotModifiedError(f"Object {key!r} not modified", etag=meta.etag)
            total_size = meta.size
            if total_size == 0 or start >= total_size:
                raise RangeNotSatisfiableError(
                    f"Range bytes={start}-{end} not satisfiable for size {total_size}",
                    total_size=total_size,
                )
            effective_end = min(end, total_size - 1)
            length = effective_end - start + 1
            fh = self._open_readonly_nofollow(data_path)
            self._range_reads += 1

        def _on_chunk(n: int) -> None:
            with self._lock:
                self._bytes_read += n

        def _chunks() -> Iterator[bytes]:
            fh.seek(start)
            remaining = length
            while remaining > 0:
                piece = fh.read(min(chunk_size, remaining))
                if not piece:
                    break
                remaining -= len(piece)
                yield piece

        return ByteStream(
            metadata=meta,
            status=206,
            content_length=length,
            chunks=_chunks(),
            close_callback=fh.close,
            content_range=f"bytes {start}-{effective_end}/{total_size}",
            total_size=total_size,
            on_chunk=_on_chunk,
        )

    def open_full(
        self,
        key: str,
        *,
        chunk_size: int = 65536,
        if_none_match: str | None = None,
    ) -> ByteStream:
        if chunk_size <= 0:
            raise ValueError(f"chunk_size must be positive: {chunk_size!r}")

        with self._lock:
            data_path, meta_path = self._resolve_paths(key)
            meta = self._read_metadata_locked(key, data_path, meta_path)
            if if_none_match_matches(if_none_match, meta.etag):
                raise NotModifiedError(f"Object {key!r} not modified", etag=meta.etag)
            fh = self._open_readonly_nofollow(data_path)
            self._full_reads += 1

        def _on_chunk(n: int) -> None:
            with self._lock:
                self._bytes_read += n

        def _chunks() -> Iterator[bytes]:
            while True:
                piece = fh.read(chunk_size)
                if not piece:
                    break
                yield piece

        return ByteStream(
            metadata=meta,
            status=200,
            content_length=meta.size,
            chunks=_chunks(),
            close_callback=fh.close,
            content_range=None,
            total_size=meta.size,
            on_chunk=_on_chunk,
        )

    def put_object(
        self,
        key: str,
        data: bytes,
        *,
        content_type: str = "application/octet-stream",
        metadata: Mapping[str, str] | None = None,
        if_match: str | None = None,
        if_none_match: str | None = None,
    ) -> ObjectMetadata:
        digest = sha256_hex(data)
        custom_meta: dict[str, str] = {}
        if metadata:
            for k, v in metadata.items():
                lk = str(k).strip().lower()
                val = str(v)
                if lk == "sha256" and val.strip().lower() != digest:
                    raise StorageRequestError(
                        f"Provided sha256 metadata {val!r} does not match payload digest {digest!r}",
                        code="BadDigest",
                        status=400,
                    )
                custom_meta[lk] = val
        custom_meta["sha256"] = digest

        with self._lock:
            parts = _validate_fs_key(key)
            data_path = self._assert_no_symlinks(self._root, parts)
            meta_parts = parts[:-1] + [f"{parts[-1]}.meta.json"]
            meta_path = self._assert_no_symlinks(self._meta_root, meta_parts)
            self._assert_no_path_type_collision(self._root, parts, key)
            self._assert_no_path_type_collision(self._meta_root, meta_parts, key)

            exists = data_path.is_file()
            existing_meta = (
                self._read_metadata_locked(key, data_path, meta_path) if exists else None
            )

            if if_none_match is not None and exists and existing_meta is not None:
                if if_none_match_matches(if_none_match, existing_meta.etag):
                    raise PreconditionFailedError(
                        f"Precondition If-None-Match failed for existing key {key!r}",
                        code="PreconditionFailed",
                        status=412,
                    )

            if if_match is not None:
                if not exists or existing_meta is None:
                    raise PreconditionFailedError(
                        f"Precondition If-Match failed: key {key!r} does not exist",
                        code="PreconditionFailed",
                        status=412,
                    )
                if not if_match_matches(if_match, existing_meta.etag):
                    raise PreconditionFailedError(
                        f"Precondition If-Match ETag mismatch for key {key!r}",
                        code="PreconditionFailed",
                        status=412,
                    )

            etag = normalize_strong_etag(digest)
            last_modified = _http_now()

            self._atomic_write_bytes(data_path, data)
            meta_payload = json.dumps(
                {
                    "etag": etag,
                    "content_type": content_type,
                    "last_modified": last_modified,
                    "metadata": custom_meta,
                },
                sort_keys=True,
            ).encode("utf-8")
            self._atomic_write_bytes(meta_path, meta_payload)
            self._bytes_written += len(data)
            return ObjectMetadata(
                key=key,
                size=len(data),
                etag=etag,
                content_type=content_type,
                last_modified=last_modified,
                metadata=custom_meta,
            )

    def delete_object(self, key: str) -> None:
        with self._lock:
            data_path, meta_path = self._resolve_paths(key)
            if data_path.is_file():
                data_path.unlink()
            if meta_path.is_file():
                meta_path.unlink()
            self._prune_empty_parents(data_path.parent, self._root)
            self._prune_empty_parents(meta_path.parent, self._meta_root)

    def _prune_empty_parents(self, directory: Path, stop_at: Path) -> None:
        current = directory
        while current != stop_at and current.is_relative_to(stop_at):
            try:
                current.rmdir()
            except OSError:
                break
            current = current.parent

    def list_objects(
        self,
        prefix: str = "",
        *,
        max_keys: int = 1000,
        continuation_token: str | None = None,
    ) -> ListObjectsResult:
        if max_keys <= 0:
            raise ValueError(f"max_keys must be positive: {max_keys!r}")
        with self._lock:
            all_keys: list[str] = []
            for dirpath, dirnames, filenames in os.walk(self._root, followlinks=False):
                current_dir = Path(dirpath)
                # Exclude internal metadata tree, hidden directories, and symlinks.
                dirnames[:] = sorted(
                    d
                    for d in dirnames
                    if d != _META_DIR_NAME
                    and not d.startswith(".")
                    and not (current_dir / d).is_symlink()
                )
                for fname in sorted(filenames):
                    if fname.startswith("."):
                        continue
                    fpath = current_dir / fname
                    if fpath.is_symlink():
                        continue
                    rel = fpath.relative_to(self._root).as_posix()
                    if prefix and not rel.startswith(prefix):
                        continue
                    if continuation_token is not None and rel <= continuation_token:
                        continue
                    all_keys.append(rel)

            all_keys.sort()
            page_keys = all_keys[:max_keys]
            is_truncated = len(all_keys) > max_keys
            next_token = page_keys[-1] if is_truncated and page_keys else None

            results: list[ObjectMetadata] = []
            for key in page_keys:
                data_path, meta_path = self._resolve_paths(key)
                results.append(self._read_metadata_locked(key, data_path, meta_path))
            return ListObjectsResult(
                keys=tuple(results),
                is_truncated=is_truncated,
                next_continuation_token=next_token,
            )


def hashlib_sha256_file(handle) -> str:
    import hashlib

    hasher = hashlib.sha256()
    with handle:
        while True:
            chunk = handle.read(65536)
            if not chunk:
                break
            hasher.update(chunk)
    return hasher.hexdigest()
