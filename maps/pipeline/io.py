"""Dual-backend storage I/O, symlink containment, atomic pointers, and PMTiles v3 verification."""

from __future__ import annotations

import bisect
import contextlib
import errno
import hashlib
import json
import os
import secrets
import stat
import threading
import zlib
from collections.abc import Callable, Iterator, Mapping
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

try:
    import fcntl
except ImportError:  # pragma: no cover - POSIX hosts always provide fcntl
    fcntl = None  # type: ignore[assignment]

from maps.manifest import ManifestLoadError, parse_json_strict
from maps.pipeline.config import MonitorConfig, PipelineConfig
from maps.pipeline.errors import PipelineConfigError, PipelineRejectionError
from maps.server.pmtiles import (
    HEADER_SIZE,
    ROOT_DIRECTORY_PROBE_BYTES,
    Compression,
    PMTilesError,
    PMTilesHeader,
    decode_directory,
    decode_varint,
)
from maps.storage.errors import (
    ObjectNotFoundError,
    PreconditionFailedError,
    StorageError,
)
from maps.storage.keys import (
    BucketZone,
    content_type_for_filename,
    parse_published_edition_key,
    published_current_pointer_key,
    published_edition_key,
    published_history_key,
    validate_build_id,
    validate_edition,
    validate_key_for_zone,
)
from maps.storage.policy import BucketConfig, PrincipalRole
from maps.storage.s3v4 import S3V4Client
from maps.storage.sigv4 import sha256_hex
from maps.storage.store import (
    ObjectMetadata,
    ObjectStore,
    ScopedObjectStore,
    normalize_strong_etag,
)

_O_NOFOLLOW = getattr(os, "O_NOFOLLOW", 0)
_MAX_METADATA_JSON_BYTES = 5 * 1024 * 1024
_STREAM_CHUNK_BYTES = 65536
_MAX_PMTILES_METADATA_BYTES = 4 * 1024 * 1024
_MAX_PMTILES_DIRECTORY_BYTES = 4 * 1024 * 1024
_MAX_PMTILES_TOTAL_DECOMPRESSED_DIR_BYTES = 16 * 1024 * 1024
_MAX_PMTILES_TOTAL_ENTRIES = 1_000_000
_MAX_PMTILES_LEAF_SLICE_BYTES = 1 * 1024 * 1024
_MAX_PMTILES_TOTAL_LEAF_BYTES = 4 * 1024 * 1024
_MAX_PMTILES_LEAF_ENTRIES = 4096
_MAX_PMTILES_LEAF_DEPTH = 3
_MAX_PMTILES_GZIP_MEMBERS = 16
_GZIP_FEED_CHUNK_BYTES = _STREAM_CHUNK_BYTES
MAX_JSON_NESTING_DEPTH = 64


def assert_max_json_depth(
    obj: Any,
    *,
    max_depth: int = MAX_JSON_NESTING_DEPTH,
    source: str = "json",
    code: str = "invalid_manifest",
) -> None:
    """Iteratively reject excessively nested JSON structures without using Python call recursion."""
    limit = max(1, int(max_depth))
    if not isinstance(obj, (Mapping, list, tuple)):
        return
    stack: list[tuple[Any, int]] = [(obj, 1)]
    while stack:
        current, depth = stack.pop()
        if depth > limit:
            raise PipelineRejectionError(
                f"{source}: JSON nesting depth exceeds maximum allowed ({limit})",
                code=code,
            )
        if isinstance(current, Mapping):
            next_depth = depth + 1
            for val in current.values():
                if isinstance(val, (Mapping, list, tuple)):
                    if next_depth > limit:
                        raise PipelineRejectionError(
                            f"{source}: JSON nesting depth exceeds maximum allowed ({limit})",
                            code=code,
                        )
                    stack.append((val, next_depth))
        elif isinstance(current, (list, tuple)):
            next_depth = depth + 1
            for item in current:
                if isinstance(item, (Mapping, list, tuple)):
                    if next_depth > limit:
                        raise PipelineRejectionError(
                            f"{source}: JSON nesting depth exceeds maximum allowed ({limit})",
                            code=code,
                        )
                    stack.append((item, next_depth))


def utc_now_iso() -> str:
    """Return current UTC timestamp formatted as ISO-8601 Z string."""
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_timestamp_utc(raw: str | None) -> datetime | None:
    """Parse RFC 2822 (IMF-fixdate) or ISO-8601 UTC timestamp strings into aware UTC datetimes."""
    if not raw or not isinstance(raw, str):
        return None
    text = raw.strip()
    if not text:
        return None
    try:
        iso_text = text[:-1] + "+00:00" if text.endswith(("Z", "z")) else text
        dt = datetime.fromisoformat(iso_text)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except ValueError:
        pass
    try:
        dt = parsedate_to_datetime(text)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except (TypeError, ValueError, IndexError):
        return None


def _has_nul(path: Path | str) -> bool:
    return "\x00" in str(path)


def ensure_safe_directory(
    directory: Path | str,
    *,
    label: str = "directory",
    create: bool = False,
) -> Path:
    """Validate that directory is a real, non-symlink directory and return its canonical path."""
    if _has_nul(directory) or (isinstance(directory, str) and not directory.strip()):
        raise PipelineRejectionError(
            f"Invalid {label} path",
            code="invalid_directory",
        )
    raw = Path(directory)
    try:
        st = os.lstat(raw)
    except FileNotFoundError as exc:
        if not create:
            raise PipelineRejectionError(
                f"{label} does not exist",
                code="missing_directory",
            ) from exc
        try:
            raw.mkdir(parents=True, exist_ok=True)
            st = os.lstat(raw)
        except OSError as mk_exc:
            raise PipelineRejectionError(
                f"Cannot create {label}: {mk_exc.strerror or type(mk_exc).__name__}",
                code="directory_io_error",
            ) from mk_exc
    except OSError as exc:
        raise PipelineRejectionError(
            f"Cannot inspect {label}: {exc.strerror or type(exc).__name__}",
            code="directory_io_error",
        ) from exc

    if stat.S_ISLNK(st.st_mode):
        raise PipelineRejectionError(
            f"Refusing symlink for {label}",
            code="symlink_rejected",
        )
    if not stat.S_ISDIR(st.st_mode):
        raise PipelineRejectionError(
            f"{label} is not a directory",
            code="invalid_directory",
        )
    return raw.resolve()


def safe_join_relative(root: Path, rel_key: str) -> Path:
    """Resolve rel_key strictly inside root, rejecting traversal, hidden names, and symlinks."""
    if not isinstance(rel_key, str) or not rel_key:
        raise PipelineRejectionError("Relative path key must be non-empty", code="invalid_key")
    if rel_key.startswith("/") or rel_key.endswith("/") or "//" in rel_key:
        raise PipelineRejectionError(
            f"Relative key has forbidden slashes: {rel_key!r}",
            code="invalid_key",
        )
    if any(ch in rel_key for ch in ("\\", "%", "\x00")) or any(
        ord(ch) < 32 or ord(ch) == 127 for ch in rel_key
    ):
        raise PipelineRejectionError(
            f"Relative key contains unsafe characters: {rel_key!r}",
            code="invalid_key",
        )
    parts = rel_key.split("/")
    current = root
    for part in parts:
        if not part or part in (".", "..") or ".." in part or part.startswith("."):
            raise PipelineRejectionError(
                f"Traversal or hidden segment rejected in key: {rel_key!r}",
                code="invalid_key",
            )
        current = current / part
        try:
            st = os.lstat(current)
        except FileNotFoundError:
            st = None
        except OSError as exc:
            raise PipelineRejectionError(
                f"Cannot inspect path segment: {exc.strerror or type(exc).__name__}",
                code="io_error",
            ) from exc
        if st is not None and stat.S_ISLNK(st.st_mode):
            raise PipelineRejectionError(
                f"Refusing symlink inside storage root for key: {rel_key!r}",
                code="symlink_rejected",
            )
    resolved = current.resolve(strict=False)
    if not resolved.is_relative_to(root):
        raise PipelineRejectionError(
            f"Path escapes storage root: {rel_key!r}",
            code="path_escape",
        )
    return current


def path_is_inside_directory(path: Path | str, forbidden_dir: Path | str | None) -> bool:
    """Lexically/canonically check whether path falls inside forbidden_dir without reading its contents."""
    if forbidden_dir is None:
        return False
    if isinstance(forbidden_dir, str) and not forbidden_dir.strip():
        return False
    if _has_nul(path) or _has_nul(forbidden_dir):
        return False
    try:
        lex_target = Path(os.path.normpath(os.path.abspath(str(path))))
        lex_restricted = Path(os.path.normpath(os.path.abspath(str(forbidden_dir))))
        if lex_target == lex_restricted or lex_target.is_relative_to(lex_restricted):
            return True
    except (OSError, ValueError):
        pass
    try:
        target = Path(os.path.realpath(str(path)))
        restricted = Path(os.path.realpath(str(forbidden_dir)))
        if target == restricted or target.is_relative_to(restricted):
            return True
    except (OSError, ValueError, RuntimeError):
        pass
    return False


def resolve_restricted_dir_guard(restricted_dir: Path | str | None = None) -> Path | str | None:
    """Resolve the configured restricted directory path from explicit arg or environment."""
    if restricted_dir is not None:
        if isinstance(restricted_dir, str):
            cleaned = restricted_dir.strip()
            if cleaned:
                return cleaned
        else:
            return restricted_dir
    for env_name in ("MAPS_RESTRICTED_DIR", "RESTRICTED_DIR"):
        raw = os.environ.get(env_name, "").strip()
        if raw:
            return raw
    return None


def reject_if_restricted_path(
    path: Path | str | None,
    restricted_dir: Path | str | None = None,
    *,
    label: str = "path",
) -> None:
    """Raise PipelineRejectionError(code='restricted_path_denied') if path falls inside restricted_dir."""
    if path is None:
        return
    guard = resolve_restricted_dir_guard(restricted_dir)
    if path_is_inside_directory(path, guard):
        raise PipelineRejectionError(
            f"Refusing {label} located inside restricted directory",
            code="restricted_path_denied",
        )


def read_bytes_safe(
    root: Path,
    rel_key: str,
    *,
    max_bytes: int | None = None,
) -> bytes:
    """Read a regular non-symlink file strictly confined within root."""
    target = safe_join_relative(root, rel_key)
    flags = os.O_RDONLY | _O_NOFOLLOW
    try:
        fd = os.open(target, flags)
    except FileNotFoundError:
        raise
    except OSError as exc:
        if exc.errno == errno.ELOOP:
            raise PipelineRejectionError(
                f"Refusing symlink while reading {rel_key!r}",
                code="symlink_rejected",
            ) from exc
        raise PipelineRejectionError(
            f"Unable to open {rel_key!r}: {exc.strerror or type(exc).__name__}",
            code="io_error",
        ) from exc

    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise PipelineRejectionError(
                f"Target {rel_key!r} is not a regular file",
                code="invalid_file_type",
            )
        if max_bytes is not None and st.st_size > max_bytes:
            raise PipelineRejectionError(
                f"File {rel_key!r} size {st.st_size} exceeds limit {max_bytes}",
                code="file_too_large",
            )
        with os.fdopen(fd, "rb") as handle:
            fd = -1
            if max_bytes is None:
                return handle.read()
            data = handle.read(max_bytes + 1)
            if len(data) > max_bytes:
                raise PipelineRejectionError(
                    f"File {rel_key!r} exceeds limit {max_bytes}",
                    code="file_too_large",
                )
            return data
    finally:
        if fd != -1:
            try:
                os.close(fd)
            except OSError:
                pass


def read_external_file_no_symlink(path: Path | str, *, label: str = "file") -> bytes:
    """Read a regular non-symlink local file outside a storage root (e.g., staged artifact input)."""
    if _has_nul(path):
        raise PipelineRejectionError(f"Invalid {label} path", code="invalid_path")
    target = Path(path)
    try:
        st = os.lstat(target)
    except FileNotFoundError as exc:
        raise PipelineRejectionError(f"Missing {label}", code="missing_file") from exc
    except OSError as exc:
        raise PipelineRejectionError(
            f"Cannot inspect {label}: {exc.strerror or type(exc).__name__}",
            code="io_error",
        ) from exc
    if stat.S_ISLNK(st.st_mode):
        raise PipelineRejectionError(
            f"Refusing symlink for {label}",
            code="symlink_rejected",
        )
    if not stat.S_ISREG(st.st_mode):
        raise PipelineRejectionError(
            f"{label} is not a regular file",
            code="invalid_file_type",
        )
    flags = os.O_RDONLY | _O_NOFOLLOW
    try:
        fd = os.open(target, flags)
    except OSError as exc:
        if exc.errno == errno.ELOOP:
            raise PipelineRejectionError(
                f"Refusing symlink for {label}",
                code="symlink_rejected",
            ) from exc
        raise PipelineRejectionError(
            f"Unable to read {label}: {exc.strerror or type(exc).__name__}",
            code="io_error",
        ) from exc
    try:
        f_st = os.fstat(fd)
        if not stat.S_ISREG(f_st.st_mode):
            raise PipelineRejectionError(
                f"{label} is not a regular file",
                code="invalid_file_type",
            )
        with os.fdopen(fd, "rb") as handle:
            fd = -1
            return handle.read()
    finally:
        if fd != -1:
            try:
                os.close(fd)
            except OSError:
                pass


def write_bytes_atomic(root: Path, rel_key: str, data: bytes) -> Path:
    """Atomically write bytes strictly inside root using fsync + os.replace (zero torn reads)."""
    dest = safe_join_relative(root, rel_key)
    parent = dest.parent
    parent.mkdir(parents=True, exist_ok=True)
    # Re-verify parent containment after mkdir.
    safe_join_relative(root, rel_key)

    tmp_name = f".tmp.{os.getpid()}.{threading.get_ident()}.{secrets.token_hex(8)}"
    tmp_path = parent / tmp_name
    flags = os.O_CREAT | os.O_EXCL | os.O_WRONLY | _O_NOFOLLOW
    fd = -1
    try:
        fd = os.open(tmp_path, flags, 0o644)
        with os.fdopen(fd, "wb") as handle:
            fd = -1
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, dest)
        try:
            dir_fd = os.open(parent, os.O_RDONLY)
            try:
                os.fsync(dir_fd)
            finally:
                os.close(dir_fd)
        except OSError:
            pass
    except Exception:
        if fd != -1:
            try:
                os.close(fd)
            except OSError:
                pass
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise
    return dest


def hash_local_file_safe(root: Path, rel_key: str) -> tuple[int, str]:
    """Stream a regular non-symlink file inside root in 64 KiB chunks to compute (size, sha256)."""
    target = safe_join_relative(root, rel_key)
    flags = os.O_RDONLY | _O_NOFOLLOW
    try:
        fd = os.open(target, flags)
    except FileNotFoundError:
        raise
    except OSError as exc:
        if exc.errno == errno.ELOOP:
            raise PipelineRejectionError(
                f"Refusing symlink while hashing {rel_key!r}",
                code="symlink_rejected",
            ) from exc
        raise PipelineRejectionError(
            f"Unable to open {rel_key!r}: {exc.strerror or type(exc).__name__}",
            code="io_error",
        ) from exc

    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise PipelineRejectionError(
                f"Target {rel_key!r} is not a regular file",
                code="invalid_file_type",
            )
        hasher = hashlib.sha256()
        total = 0
        with os.fdopen(fd, "rb") as handle:
            fd = -1
            while True:
                chunk = handle.read(_STREAM_CHUNK_BYTES)
                if not chunk:
                    break
                hasher.update(chunk)
                total += len(chunk)
        return total, hasher.hexdigest()
    finally:
        if fd != -1:
            try:
                os.close(fd)
            except OSError:
                pass


def copy_file_atomic(
    src_path: Path | str,
    dst_root: Path,
    dst_rel_key: str,
    *,
    label: str = "file",
) -> tuple[Path, int, str]:
    """Stream-copy a regular non-symlink file atomically into dst_root in 64 KiB chunks."""
    if _has_nul(src_path):
        raise PipelineRejectionError(f"Invalid {label} path", code="invalid_path")
    source = Path(src_path)
    try:
        src_st = os.lstat(source)
    except FileNotFoundError as exc:
        raise PipelineRejectionError(f"Missing {label}", code="missing_file") from exc
    except OSError as exc:
        raise PipelineRejectionError(
            f"Cannot inspect {label}: {exc.strerror or type(exc).__name__}",
            code="io_error",
        ) from exc
    if stat.S_ISLNK(src_st.st_mode):
        raise PipelineRejectionError(f"Refusing symlink for {label}", code="symlink_rejected")
    if not stat.S_ISREG(src_st.st_mode):
        raise PipelineRejectionError(f"{label} is not a regular file", code="invalid_file_type")

    dest = safe_join_relative(dst_root, dst_rel_key)
    parent = dest.parent
    parent.mkdir(parents=True, exist_ok=True)
    safe_join_relative(dst_root, dst_rel_key)

    tmp_name = f".tmp.{os.getpid()}.{threading.get_ident()}.{secrets.token_hex(8)}"
    tmp_path = parent / tmp_name
    src_fd = -1
    dst_fd = -1
    hasher = hashlib.sha256()
    total = 0
    try:
        try:
            src_fd = os.open(source, os.O_RDONLY | _O_NOFOLLOW)
        except OSError as exc:
            if exc.errno == errno.ELOOP:
                raise PipelineRejectionError(
                    f"Refusing symlink for {label}", code="symlink_rejected"
                ) from exc
            raise PipelineRejectionError(
                f"Unable to read {label}: {exc.strerror or type(exc).__name__}",
                code="io_error",
            ) from exc
        if not stat.S_ISREG(os.fstat(src_fd).st_mode):
            raise PipelineRejectionError(f"{label} is not a regular file", code="invalid_file_type")

        dst_fd = os.open(tmp_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY | _O_NOFOLLOW, 0o644)
        with os.fdopen(src_fd, "rb") as src_fh, os.fdopen(dst_fd, "wb") as dst_fh:
            src_fd = -1
            dst_fd = -1
            while True:
                chunk = src_fh.read(_STREAM_CHUNK_BYTES)
                if not chunk:
                    break
                dst_fh.write(chunk)
                hasher.update(chunk)
                total += len(chunk)
            dst_fh.flush()
            os.fsync(dst_fh.fileno())
        os.replace(tmp_path, dest)
        try:
            dir_fd = os.open(parent, os.O_RDONLY)
            try:
                os.fsync(dir_fd)
            finally:
                os.close(dir_fd)
        except OSError:
            pass
    except Exception:
        for open_fd in (src_fd, dst_fd):
            if open_fd != -1:
                try:
                    os.close(open_fd)
                except OSError:
                    pass
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise
    return dest, total, hasher.hexdigest()


def copy_file_immutable_local(
    src_root: Path,
    src_rel_key: str,
    dst_root: Path,
    dst_rel_key: str,
    *,
    expected_size: int,
    expected_sha: str,
    allow_identical_reuse: bool = True,
) -> tuple[Path, bool, int]:
    """Stream-copy an immutable local file in O(1) RAM using POSIX atomic create-only os.link."""
    dest = safe_join_relative(dst_root, dst_rel_key)
    try:
        st = os.lstat(dest)
    except FileNotFoundError:
        st = None
    if st is not None:
        if stat.S_ISLNK(st.st_mode):
            raise PipelineRejectionError(
                f"Refusing symlink at immutable target {dst_rel_key!r}",
                code="symlink_rejected",
            )
        if not allow_identical_reuse:
            raise PipelineRejectionError(
                f"Immutability violation: {dst_rel_key!r} already exists in published storage",
                code="immutability_violation",
            )
        existing_size, existing_sha = hash_local_file_safe(dst_root, dst_rel_key)
        if existing_size != expected_size or existing_sha != expected_sha:
            raise PipelineRejectionError(
                f"Immutability violation: published object {dst_rel_key!r} already exists with different bytes",
                code="immutability_violation",
            )
        return dest, False, existing_size

    src_path = safe_join_relative(src_root, src_rel_key)
    try:
        src_st = os.lstat(src_path)
    except FileNotFoundError as exc:
        raise PipelineRejectionError(f"Missing {src_rel_key}", code="missing_file") from exc
    except OSError as exc:
        raise PipelineRejectionError(
            f"Cannot inspect {src_rel_key}: {exc.strerror or type(exc).__name__}",
            code="io_error",
        ) from exc
    if stat.S_ISLNK(src_st.st_mode):
        raise PipelineRejectionError(f"Refusing symlink for {src_rel_key}", code="symlink_rejected")
    if not stat.S_ISREG(src_st.st_mode):
        raise PipelineRejectionError(
            f"{src_rel_key} is not a regular file", code="invalid_file_type"
        )

    parent = dest.parent
    parent.mkdir(parents=True, exist_ok=True)
    safe_join_relative(dst_root, dst_rel_key)

    tmp_name = f".tmp.{os.getpid()}.{threading.get_ident()}.{secrets.token_hex(8)}"
    tmp_path = parent / tmp_name
    src_fd = -1
    dst_fd = -1
    hasher = hashlib.sha256()
    copied_size = 0
    try:
        try:
            src_fd = os.open(src_path, os.O_RDONLY | _O_NOFOLLOW)
        except OSError as exc:
            if exc.errno == errno.ELOOP:
                raise PipelineRejectionError(
                    f"Refusing symlink for {src_rel_key}", code="symlink_rejected"
                ) from exc
            raise PipelineRejectionError(
                f"Unable to read {src_rel_key}: {exc.strerror or type(exc).__name__}",
                code="io_error",
            ) from exc
        if not stat.S_ISREG(os.fstat(src_fd).st_mode):
            raise PipelineRejectionError(
                f"{src_rel_key} is not a regular file", code="invalid_file_type"
            )

        dst_fd = os.open(tmp_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY | _O_NOFOLLOW, 0o644)
        with os.fdopen(src_fd, "rb") as src_fh, os.fdopen(dst_fd, "wb") as dst_fh:
            src_fd = -1
            dst_fd = -1
            while True:
                chunk = src_fh.read(_STREAM_CHUNK_BYTES)
                if not chunk:
                    break
                dst_fh.write(chunk)
                hasher.update(chunk)
                copied_size += len(chunk)
            dst_fh.flush()
            os.fsync(dst_fh.fileno())

        copied_sha = hasher.hexdigest()
        if copied_size != expected_size or copied_sha != expected_sha:
            raise PipelineRejectionError(
                f"Candidate asset {src_rel_key!r} changed during streaming promotion copy",
                code="checksum_mismatch",
            )

        try:
            os.link(tmp_path, dest)
        except FileExistsError:
            try:
                race_st = os.lstat(dest)
            except OSError as exc:
                raise PipelineRejectionError(
                    f"Immutability violation: unable to verify concurrent target {dst_rel_key!r}",
                    code="immutability_violation",
                ) from exc
            if stat.S_ISLNK(race_st.st_mode):
                raise PipelineRejectionError(
                    f"Refusing symlink at immutable target {dst_rel_key!r}",
                    code="symlink_rejected",
                )
            if not allow_identical_reuse:
                raise PipelineRejectionError(
                    f"Immutability violation: {dst_rel_key!r} already exists in published storage",
                    code="immutability_violation",
                )
            existing_size, existing_sha = hash_local_file_safe(dst_root, dst_rel_key)
            if existing_size != expected_size or existing_sha != expected_sha:
                raise PipelineRejectionError(
                    f"Immutability violation: published object {dst_rel_key!r} already exists with different bytes",
                    code="immutability_violation",
                )
            return dest, False, existing_size

        try:
            dir_fd = os.open(parent, os.O_RDONLY)
            try:
                os.fsync(dir_fd)
            finally:
                os.close(dir_fd)
        except OSError:
            pass
    finally:
        for open_fd in (src_fd, dst_fd):
            if open_fd != -1:
                try:
                    os.close(open_fd)
                except OSError:
                    pass
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
    return dest, True, copied_size


def write_bytes_immutable_local(
    root: Path,
    rel_key: str,
    data: bytes,
    *,
    allow_identical_reuse: bool = True,
) -> tuple[Path, bool]:
    """Write an immutable local file via POSIX atomic create-only os.link; never overwrites dest."""
    dest = safe_join_relative(root, rel_key)
    expected_sha = sha256_hex(data)
    expected_size = len(data)
    try:
        st = os.lstat(dest)
    except FileNotFoundError:
        st = None
    if st is not None:
        if stat.S_ISLNK(st.st_mode):
            raise PipelineRejectionError(
                f"Refusing symlink at immutable target {rel_key!r}",
                code="symlink_rejected",
            )
        if not allow_identical_reuse:
            raise PipelineRejectionError(
                f"Immutability violation: {rel_key!r} already exists in published storage",
                code="immutability_violation",
            )
        existing_size, existing_sha = hash_local_file_safe(root, rel_key)
        if existing_size != expected_size or existing_sha != expected_sha:
            raise PipelineRejectionError(
                f"Immutability violation: published object {rel_key!r} already exists with different bytes",
                code="immutability_violation",
            )
        return dest, False

    parent = dest.parent
    parent.mkdir(parents=True, exist_ok=True)
    safe_join_relative(root, rel_key)

    tmp_name = f".tmp.{os.getpid()}.{threading.get_ident()}.{secrets.token_hex(8)}"
    tmp_path = parent / tmp_name
    flags = os.O_CREAT | os.O_EXCL | os.O_WRONLY | _O_NOFOLLOW
    fd = -1
    try:
        fd = os.open(tmp_path, flags, 0o644)
        with os.fdopen(fd, "wb") as handle:
            fd = -1
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())

        try:
            os.link(tmp_path, dest)
        except FileExistsError:
            try:
                race_st = os.lstat(dest)
            except OSError as exc:
                raise PipelineRejectionError(
                    f"Immutability violation: unable to verify concurrent target {rel_key!r}",
                    code="immutability_violation",
                ) from exc
            if stat.S_ISLNK(race_st.st_mode):
                raise PipelineRejectionError(
                    f"Refusing symlink at immutable target {rel_key!r}",
                    code="symlink_rejected",
                )
            if not allow_identical_reuse:
                raise PipelineRejectionError(
                    f"Immutability violation: {rel_key!r} already exists in published storage",
                    code="immutability_violation",
                )
            existing_size, existing_sha = hash_local_file_safe(root, rel_key)
            if existing_size != expected_size or existing_sha != expected_sha:
                raise PipelineRejectionError(
                    f"Immutability violation: published object {rel_key!r} already exists with different bytes",
                    code="immutability_violation",
                )
            return dest, False

        try:
            dir_fd = os.open(parent, os.O_RDONLY)
            try:
                os.fsync(dir_fd)
            finally:
                os.close(dir_fd)
        except OSError:
            pass
    finally:
        if fd != -1:
            try:
                os.close(fd)
            except OSError:
                pass
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
    return dest, True


# --- S3 Client Builders & Helpers ---


def build_s3_client(
    config: BucketConfig,
    *,
    timeout_seconds: float,
    max_retries: int = 2,
    retry_backoff_seconds: float = 0.2,
) -> S3V4Client:
    """Construct an S3V4Client with an explicit validated socket timeout."""
    return S3V4Client(
        config,
        timeout_seconds=float(timeout_seconds),
        max_retries=max_retries,
        retry_backoff_seconds=retry_backoff_seconds,
    )


def build_builder_s3_stores(
    pipeline_config: PipelineConfig,
    *,
    allow_retention_delete: bool = False,
) -> tuple[ScopedObjectStore, ScopedObjectStore]:
    """Build (candidates_store, published_store) with upload_timeout_seconds propagated to S3V4Client."""
    if pipeline_config.topology is None:
        raise PipelineConfigError(
            "PipelineConfig.topology is required to construct S3 stores",
            code="missing_topology",
        )
    cand_cfg = pipeline_config.topology.get_bucket(BucketZone.CANDIDATES)
    pub_cfg = pipeline_config.topology.get_bucket(BucketZone.PUBLISHED)
    cand_client = build_s3_client(
        cand_cfg, timeout_seconds=pipeline_config.upload_timeout_seconds
    )
    pub_client = build_s3_client(
        pub_cfg, timeout_seconds=pipeline_config.upload_timeout_seconds
    )
    cand_store = ScopedObjectStore(
        cand_client,
        role=PrincipalRole.BUILDER,
        zone=BucketZone.CANDIDATES,
    )
    pub_store = ScopedObjectStore(
        pub_client,
        role=PrincipalRole.BUILDER,
        zone=BucketZone.PUBLISHED,
        allow_retention_delete=allow_retention_delete,
    )
    return cand_store, pub_store


def build_monitor_s3_store(
    monitor_config: MonitorConfig,
) -> tuple[ScopedObjectStore, S3V4Client]:
    """Build read-only map-published store & client for monitoring (zero write permissions)."""
    if monitor_config.topology is None:
        raise PipelineConfigError(
            "MonitorConfig.topology is required to construct S3 monitor store",
            code="missing_topology",
        )
    pub_cfg = monitor_config.topology.get_bucket(BucketZone.PUBLISHED)
    pub_client = build_s3_client(
        pub_cfg, timeout_seconds=monitor_config.read_timeout_seconds
    )
    pub_store = ScopedObjectStore(
        pub_client,
        role=PrincipalRole.DELIVERY,
        zone=BucketZone.PUBLISHED,
    )
    return pub_store, pub_client


def iter_all_objects(
    store: ObjectStore,
    prefix: str = "",
    *,
    max_keys: int = 1000,
) -> Iterator[ObjectMetadata]:
    """Paginate ListObjectsV2 completely across all pages for prefix."""
    cursor: str | None = None
    seen_cursors: set[str] = set()
    while True:
        page = store.list_objects(
            prefix=prefix,
            max_keys=max_keys,
            continuation_token=cursor,
        )
        yield from page.keys
        if not page.is_truncated:
            break
        next_cursor = page.next_continuation_token
        if not next_cursor or next_cursor in seen_cursors:
            break
        seen_cursors.add(next_cursor)
        cursor = next_cursor


def put_immutable_or_verify_existing_s3(
    store: ScopedObjectStore,
    key: str,
    data: bytes,
    *,
    content_type: str | None = None,
    metadata: Mapping[str, str] | None = None,
    allow_identical_reuse: bool = True,
) -> tuple[ObjectMetadata, bool]:
    """Write an immutable S3 object; on 412 reuse only after exact byte+SHA-256 verification."""
    expected_sha = sha256_hex(data)
    resolved_ct = content_type or content_type_for_filename(key.rsplit("/", 1)[-1])
    try:
        meta = store.put_immutable(
            key,
            data,
            content_type=resolved_ct,
            metadata=metadata,
        )
        return meta, True
    except PreconditionFailedError as exc:
        if not allow_identical_reuse:
            raise PipelineRejectionError(
                f"Immutability violation: published object {key!r} already exists",
                code="immutability_violation",
            ) from exc
        head = store.head_object(key)
        if head.size != len(data):
            raise PipelineRejectionError(
                f"Immutability violation: existing {key!r} size {head.size} != candidate {len(data)}",
                code="immutability_violation",
            ) from exc
        meta_sha = head.metadata.get("sha256")
        if meta_sha is not None and meta_sha.strip().lower() != expected_sha:
            raise PipelineRejectionError(
                f"Immutability violation: existing {key!r} sha256 metadata differs from candidate",
                code="immutability_violation",
            ) from exc
        # Full byte verification so shared-asset reuse never trusts stale metadata alone.
        hasher = hashlib.sha256()
        total = 0
        with store.open_full(key) as stream:
            for chunk in stream:
                hasher.update(chunk)
                total += len(chunk)
        actual_sha = hasher.hexdigest()
        if total != len(data) or actual_sha != expected_sha:
            raise PipelineRejectionError(
                f"Immutability violation: existing {key!r} bytes differ from candidate",
                code="immutability_violation",
            ) from exc
        return head, False


# --- Canonical manifests/current.json Pointer & Verification Records ---


def build_current_pointer(
    edition: str,
    *,
    manifest_sha256: str,
    previous_edition: str | None = None,
    rollback_edition: str | None = None,
    updated_by: str = "maps-pipeline",
    updated_at: str | None = None,
    rolled_back_from: str | None = None,
) -> dict[str, Any]:
    """Build canonical manifests/current.json payload emitting BOTH manifest_path and manifest_key."""
    validated_ed = validate_edition(edition)
    prev_ed = validate_edition(previous_edition) if previous_edition else None
    rb_ed = validate_edition(rollback_edition) if rollback_edition else prev_ed
    pointer: dict[str, Any] = {
        "schema_version": 1,
        "edition": validated_ed,
        "manifest_path": f"/v1/maps/manifests/{validated_ed}/manifest.json",
        "manifest_key": f"manifests/{validated_ed}/manifest.json",
        "manifest_sha256": manifest_sha256.strip().lower(),
        "previous_edition": prev_ed,
        "rollback_edition": rb_ed,
        "verified": True,
        "updated_at": updated_at or utc_now_iso(),
        "updated_by": str(updated_by).strip() or "maps-pipeline",
    }
    if rolled_back_from is not None:
        pointer["rolled_back_from"] = validate_edition(rolled_back_from)
    return pointer


def serialize_json_canonical(payload: Mapping[str, Any]) -> bytes:
    """Serialize a dict deterministically as formatted UTF-8 JSON bytes (no NaN/Infinity)."""
    try:
        return (json.dumps(payload, indent=2, sort_keys=True, allow_nan=False) + "\n").encode("utf-8")
    except RecursionError as exc:
        raise PipelineRejectionError(
            "JSON payload nesting depth exceeds serialization limit",
            code="invalid_manifest",
        ) from exc


def read_current_pointer_local(published_root: Path) -> dict[str, Any] | None:
    """Read and validate local manifests/current.json, or return None if absent."""
    try:
        raw = read_bytes_safe(published_root, "manifests/current.json", max_bytes=_MAX_METADATA_JSON_BYTES)
    except FileNotFoundError:
        return None
    try:
        doc = parse_json_strict(raw.decode("utf-8"), source="manifests/current.json")
    except (UnicodeDecodeError, ManifestLoadError, RecursionError) as exc:
        raise PipelineRejectionError(
            f"Invalid manifests/current.json: {exc}",
            code="invalid_current_pointer",
        ) from exc
    assert_max_json_depth(doc, source="manifests/current.json", code="invalid_current_pointer")
    if not isinstance(doc, dict):
        raise PipelineRejectionError(
            "manifests/current.json root must be a JSON object",
            code="invalid_current_pointer",
        )
    if "edition" in doc and doc["edition"] is not None:
        try:
            validate_edition(str(doc["edition"]))
        except ValueError as exc:
            raise PipelineRejectionError(
                f"Invalid edition in manifests/current.json: {exc}",
                code="invalid_current_pointer",
            ) from exc
    return doc


def preflight_local_pointer_lock(published_root: Path) -> None:
    """Verify manifests/ and manifests/.current.lock (if present) are non-symlinks before Gate 7 writes."""
    manifests_dir = published_root / "manifests"
    try:
        st_dir = os.lstat(manifests_dir)
    except FileNotFoundError:
        return
    except OSError as exc:
        raise PipelineRejectionError(
            f"Cannot inspect manifests directory: {exc.strerror or type(exc).__name__}",
            code="io_error",
        ) from exc
    if stat.S_ISLNK(st_dir.st_mode) or not stat.S_ISDIR(st_dir.st_mode):
        raise PipelineRejectionError(
            "Refusing symlink or non-directory for manifests/",
            code="symlink_rejected",
        )

    lock_path = manifests_dir / ".current.lock"
    try:
        st_lock = os.lstat(lock_path)
    except FileNotFoundError:
        return
    except OSError as exc:
        raise PipelineRejectionError(
            f"Cannot inspect local pointer lock file: {exc.strerror or type(exc).__name__}",
            code="io_error",
        ) from exc
    if stat.S_ISLNK(st_lock.st_mode):
        raise PipelineRejectionError(
            "Refusing symlink for local pointer lock file",
            code="symlink_rejected",
        )
    if not stat.S_ISREG(st_lock.st_mode):
        raise PipelineRejectionError(
            "Local pointer lock file is not a regular file",
            code="invalid_file_type",
        )


@contextlib.contextmanager
def local_pointer_lock(published_root: Path) -> Iterator[None]:
    """Acquire an exclusive advisory flock on published_root/manifests/.current.lock.

    Serializes local-mode read-check-replace pointer updates across concurrent writers while
    closing the lock file descriptor deterministically in ``finally`` (zero ResourceWarnings).
    """
    manifests_dir = published_root / "manifests"
    manifests_dir.mkdir(parents=True, exist_ok=True)
    try:
        st_dir = os.lstat(manifests_dir)
    except OSError as exc:
        raise PipelineRejectionError(
            f"Cannot inspect manifests directory: {exc.strerror or type(exc).__name__}",
            code="io_error",
        ) from exc
    if stat.S_ISLNK(st_dir.st_mode) or not stat.S_ISDIR(st_dir.st_mode):
        raise PipelineRejectionError(
            "Refusing symlink or non-directory for manifests/",
            code="symlink_rejected",
        )

    lock_path = manifests_dir / ".current.lock"
    flags = os.O_CREAT | os.O_RDWR | _O_NOFOLLOW
    fd = -1
    try:
        try:
            fd = os.open(lock_path, flags, 0o644)
        except OSError as exc:
            if exc.errno == errno.ELOOP:
                raise PipelineRejectionError(
                    "Refusing symlink for local pointer lock file",
                    code="symlink_rejected",
                ) from exc
            raise PipelineRejectionError(
                f"Unable to open local pointer lock file: {exc.strerror or type(exc).__name__}",
                code="io_error",
            ) from exc
        if fcntl is not None:
            fcntl.flock(fd, fcntl.LOCK_EX)
        try:
            yield
        finally:
            if fcntl is not None:
                try:
                    fcntl.flock(fd, fcntl.LOCK_UN)
                except OSError:
                    pass
    finally:
        if fd != -1:
            try:
                os.close(fd)
            except OSError:
                pass


def write_current_pointer_local(published_root: Path, pointer_doc: Mapping[str, Any]) -> bytes:
    """Atomically write manifests/current.json locally via fsync + os.replace."""
    pointer_bytes = serialize_json_canonical(pointer_doc)
    write_bytes_atomic(published_root, "manifests/current.json", pointer_bytes)
    return pointer_bytes


def read_current_pointer_s3(
    published_store: ScopedObjectStore,
) -> tuple[dict[str, Any] | None, str | None]:
    """Read manifests/current.json and its strong ETag from S3, or (None, None) if absent."""
    try:
        resp = published_store.get_object(published_current_pointer_key())
    except ObjectNotFoundError:
        return None, None
    try:
        doc = parse_json_strict(resp.body.decode("utf-8"), source="manifests/current.json")
    except (UnicodeDecodeError, ManifestLoadError, RecursionError) as exc:
        raise PipelineRejectionError(
            f"Invalid manifests/current.json: {exc}",
            code="invalid_current_pointer",
        ) from exc
    assert_max_json_depth(doc, source="manifests/current.json", code="invalid_current_pointer")
    if not isinstance(doc, dict):
        raise PipelineRejectionError(
            "manifests/current.json root must be a JSON object",
            code="invalid_current_pointer",
        )
    if "edition" in doc and doc["edition"] is not None:
        try:
            validate_edition(str(doc["edition"]))
        except ValueError as exc:
            raise PipelineRejectionError(
                f"Invalid edition in manifests/current.json: {exc}",
                code="invalid_current_pointer",
            ) from exc
    return doc, resp.metadata.etag


def is_valid_strong_etag(etag: object) -> bool:
    """Return True iff etag is a non-empty, non-wildcard, strong RFC 9110 ETag."""
    if not isinstance(etag, str):
        return False
    stripped = etag.strip()
    if not stripped or stripped == "*" or stripped.startswith(("W/", "w/")):
        return False
    normalized = normalize_strong_etag(stripped)
    return bool(normalized and normalized.strip('"').strip())


def write_current_pointer_s3(
    published_store: ScopedObjectStore,
    pointer_doc: Mapping[str, Any],
    *,
    expected_etag: str | None = None,
    require_absent: bool = False,
) -> ObjectMetadata:
    """Atomically write manifests/current.json to S3 using conditional If-Match / If-None-Match."""
    if_match: str | None = None
    if_none_match: str | None = None
    if expected_etag is not None:
        if not is_valid_strong_etag(expected_etag):
            raise PipelineRejectionError(
                "Strong ETag is required for conditional pointer update",
                code="invalid_etag",
            )
        if_match = normalize_strong_etag(str(expected_etag).strip())
    elif require_absent:
        if_none_match = "*"

    pointer_bytes = serialize_json_canonical(pointer_doc)
    try:
        return published_store.put_object(
            published_current_pointer_key(),
            pointer_bytes,
            content_type="application/json",
            metadata={
                "sha256": sha256_hex(pointer_bytes),
                "edition": str(pointer_doc["edition"]),
            },
            if_match=if_match,
            if_none_match=if_none_match,
        )
    except PreconditionFailedError as exc:
        raise PipelineRejectionError(
            "Concurrent modification detected on manifests/current.json (HTTP 412)",
            code="concurrent_pointer_conflict",
        ) from exc


def build_verification_record(
    edition: str,
    *,
    manifest_sha256: str,
    asset_count: int,
    total_size_bytes: int,
    asset_digests: Mapping[str, str],
    passed: bool = True,
    actor: str = "maps-pipeline",
    verified_at: str | None = None,
    build_id: str | None = None,
) -> dict[str, Any]:
    """Create a structured passing/failing verification audit record for an edition."""
    validated_ed = validate_edition(edition)
    record: dict[str, Any] = {
        "schema_version": 1,
        "edition": validated_ed,
        "passed": bool(passed),
        "verified_at": verified_at or utc_now_iso(),
        "verified_by": str(actor).strip() or "maps-pipeline",
        "manifest_key": f"manifests/{validated_ed}/manifest.json",
        "manifest_path": f"/v1/maps/manifests/{validated_ed}/manifest.json",
        "manifest_sha256": manifest_sha256.strip().lower(),
        "asset_count": int(asset_count),
        "total_size_bytes": int(total_size_bytes),
        "asset_digests": dict(sorted(asset_digests.items())),
    }
    if build_id is not None:
        record["build_id"] = validate_build_id(build_id)
    return record


def write_verification_records_local(
    published_root: Path,
    edition: str,
    record: Mapping[str, Any],
) -> list[str]:
    """Write BOTH manifests/<edition>/verification.json and manifests/history/<edition>.json locally."""
    validated_ed = validate_edition(edition)
    payload = serialize_json_canonical(record)
    ver_key = f"manifests/{validated_ed}/verification.json"
    hist_key = published_history_key(validated_ed)
    write_bytes_atomic(published_root, ver_key, payload)
    write_bytes_atomic(published_root, hist_key, payload)
    return [ver_key, hist_key]


def read_verification_record_local(
    published_root: Path,
    edition: str,
) -> dict[str, Any] | None:
    """Read local verification evidence from manifests/<edition>/verification.json or history/<edition>.json."""
    validated_ed = validate_edition(edition)
    ver_key = f"manifests/{validated_ed}/verification.json"
    hist_key = published_history_key(validated_ed)
    for key in (ver_key, hist_key):
        try:
            raw = read_bytes_safe(published_root, key, max_bytes=_MAX_METADATA_JSON_BYTES)
        except FileNotFoundError:
            continue
        try:
            parsed = parse_json_strict(raw.decode("utf-8"), source=key)
            assert_max_json_depth(parsed, source=key, code="invalid_verification_record")
        except (UnicodeDecodeError, ManifestLoadError, RecursionError, PipelineRejectionError):
            return {"edition": validated_ed, "passed": False, "source": key, "error": "invalid_json"}
        if isinstance(parsed, dict):
            return parsed
        return {"edition": validated_ed, "passed": False, "source": key, "error": "not_object"}
    return None


def write_verification_record_s3(
    published_store: ScopedObjectStore,
    edition: str,
    record: Mapping[str, Any],
) -> ObjectMetadata:
    """Persist immutable verification audit record at manifests/history/<edition>.json in S3."""
    hist_key = published_history_key(validate_edition(edition))
    payload = serialize_json_canonical(record)
    meta, _ = put_immutable_or_verify_existing_s3(
        published_store,
        hist_key,
        payload,
        content_type="application/json",
        metadata={"edition": validate_edition(edition), "passed": str(bool(record.get("passed"))).lower()},
        allow_identical_reuse=True,
    )
    return meta


def read_verification_record_s3(
    published_store: ScopedObjectStore,
    edition: str,
) -> dict[str, Any] | None:
    """Read verification evidence from manifests/history/<edition>.json in S3."""
    hist_key = published_history_key(validate_edition(edition))
    try:
        resp = published_store.get_object(hist_key)
    except ObjectNotFoundError:
        return None
    try:
        parsed = parse_json_strict(resp.body.decode("utf-8"), source=hist_key)
        assert_max_json_depth(parsed, source=hist_key, code="invalid_verification_record")
    except (UnicodeDecodeError, ManifestLoadError, RecursionError, PipelineRejectionError):
        return {"edition": edition, "passed": False, "source": hist_key, "error": "invalid_json"}
    return parsed if isinstance(parsed, dict) else None


# --- Asset Key & Candidate Resolution ---


def resolve_hosted_asset_storage_key(asset: Mapping[str, Any]) -> tuple[str, str, str, str]:
    """Resolve (storage_key, asset_id, asset_edition, filename) for a hosted manifest asset."""
    asset_id = str(asset.get("id", "")).strip()
    asset_edition = str(asset.get("edition", "")).strip()
    if not asset_id or not asset_edition:
        raise PipelineRejectionError(
            "Hosted asset descriptor missing 'id' or 'edition'",
            code="invalid_asset_descriptor",
        )

    explicit_key = asset.get("storage_key")
    if isinstance(explicit_key, str) and explicit_key.strip():
        try:
            key = validate_key_for_zone(BucketZone.PUBLISHED, explicit_key.strip())
            parsed_id, parsed_ed, fname = parse_published_edition_key(key)
        except ValueError as exc:
            raise PipelineRejectionError(
                f"Invalid storage_key for asset {asset_id!r}: {exc}",
                code="invalid_asset_key",
            ) from exc
        if parsed_id != asset_id or parsed_ed != asset_edition:
            raise PipelineRejectionError(
                f"Asset storage_key {key!r} does not match id={asset_id!r}, edition={asset_edition!r}",
                code="invalid_asset_key",
            )
        return key, parsed_id, parsed_ed, fname

    raw_url = asset.get("url")
    if isinstance(raw_url, str) and raw_url.strip():
        url_path = urlsplit(raw_url.strip()).path.lstrip("/")
        if url_path.startswith("v1/maps/"):
            url_path = url_path[len("v1/maps/") :]
        if url_path.startswith("editions/"):
            try:
                key = validate_key_for_zone(BucketZone.PUBLISHED, url_path)
                parsed_id, parsed_ed, fname = parse_published_edition_key(key)
            except ValueError as exc:
                raise PipelineRejectionError(
                    f"Invalid asset URL path for {asset_id!r}: {exc}",
                    code="invalid_asset_key",
                ) from exc
            if parsed_id != asset_id or parsed_ed != asset_edition:
                raise PipelineRejectionError(
                    f"Asset URL path {url_path!r} does not match id={asset_id!r}, edition={asset_edition!r}",
                    code="invalid_asset_key",
                )
            return key, parsed_id, parsed_ed, fname

    filename = asset.get("filename")
    if isinstance(filename, str) and filename.strip():
        try:
            key = published_edition_key(asset_id, asset_edition, filename.strip())
            parsed_id, parsed_ed, fname = parse_published_edition_key(key)
        except ValueError as exc:
            raise PipelineRejectionError(
                f"Invalid asset filename for {asset_id!r}: {exc}",
                code="invalid_asset_key",
            ) from exc
        return key, parsed_id, parsed_ed, fname

    raise PipelineRejectionError(
        f"Cannot resolve published storage key for hosted asset {asset_id!r} ({asset_edition!r})",
        code="invalid_asset_key",
    )


def infer_local_build_id(candidate_root: Path, manifest_path: Path | None) -> str | None:
    """Infer build_id when manifest_path lies under candidate_root/builds/<build_id>/..."""
    if manifest_path is None:
        return None
    try:
        rel = manifest_path.resolve(strict=False).relative_to(candidate_root)
    except ValueError:
        return None
    parts = rel.parts
    if len(parts) >= 3 and parts[0] == "builds":
        try:
            return validate_build_id(parts[1])
        except ValueError:
            return None
    return None


def resolve_local_candidate_asset_key(
    candidate_root: Path,
    storage_key: str,
    *,
    build_id: str | None = None,
    manifest_path: Path | None = None,
) -> str:
    """Resolve relative key inside candidate_root supporting both flat and builds/<id>/ layouts."""
    effective_build = build_id or infer_local_build_id(candidate_root, manifest_path)
    candidates: list[str] = []
    if effective_build:
        validated_bid = validate_build_id(effective_build)
        candidates.append(f"builds/{validated_bid}/{storage_key}")
    candidates.append(storage_key)

    for rel in candidates:
        target = safe_join_relative(candidate_root, rel)
        try:
            st = os.lstat(target)
        except FileNotFoundError:
            continue
        if stat.S_ISLNK(st.st_mode):
            raise PipelineRejectionError(
                f"Refusing symlink for staged candidate asset {rel!r}",
                code="symlink_rejected",
            )
        if stat.S_ISREG(st.st_mode):
            return rel

    raise PipelineRejectionError(
        f"Missing staged candidate asset: {storage_key}",
        code="missing_candidate_asset",
        details={"storage_key": storage_key},
    )


# --- PMTiles v3 Binary Integrity Verification ---


def is_pmtiles_asset(asset: Mapping[str, Any], filename: str) -> bool:
    """Return True if the manifest asset is a PMTiles archive."""
    fmt = str(asset.get("format", "")).strip().lower()
    return fmt == "pmtiles" or filename.lower().endswith(".pmtiles")


def _decompress_pmtiles_bounded(
    raw: bytes,
    compression: Compression,
    *,
    max_bytes: int,
    label: str,
    section: str,
) -> bytes:
    """Decompress a PMTiles metadata or directory section with strict decompressed size bounds."""
    if compression is Compression.NONE:
        if len(raw) > max_bytes:
            raise PipelineRejectionError(
                f"PMTiles {section} size ({len(raw)} bytes) exceeds safety limit ({max_bytes}) in {label!r}",
                code="invalid_pmtiles",
            )
        return raw
    if compression is not Compression.GZIP:
        raise PipelineRejectionError(
            f"Unsupported PMTiles internal_compression {compression.name!r} in {label!r}",
            code="invalid_pmtiles",
        )
    if not raw:
        raise PipelineRejectionError(
            f"Empty gzip payload in PMTiles {section} of {label!r}",
            code="invalid_pmtiles",
        )

    out = bytearray()
    view = memoryview(raw)
    total_raw_len = len(view)
    pos = 0
    members = 0
    while pos < total_raw_len:
        members += 1
        if members > _MAX_PMTILES_GZIP_MEMBERS:
            raise PipelineRejectionError(
                f"PMTiles {section} exceeds maximum concatenated gzip members ({_MAX_PMTILES_GZIP_MEMBERS}) in {label!r}",
                code="invalid_pmtiles",
            )
        decomp = zlib.decompressobj(16 + zlib.MAX_WBITS)
        member_start = pos
        try:
            while not decomp.eof and pos < total_raw_len:
                end = min(pos + _GZIP_FEED_CHUNK_BYTES, total_raw_len)
                remaining_budget = max_bytes - len(out)
                chunk = decomp.decompress(view[pos:end], remaining_budget + 1)
                if len(chunk) > remaining_budget:
                    raise PipelineRejectionError(
                        f"PMTiles {section} decompressed size exceeds limit ({max_bytes} bytes) in {label!r}",
                        code="invalid_pmtiles",
                    )
                out.extend(chunk)
                if decomp.unconsumed_tail:
                    raise PipelineRejectionError(
                        f"PMTiles {section} decompressed size exceeds limit ({max_bytes} bytes) in {label!r}",
                        code="invalid_pmtiles",
                    )
                if decomp.eof:
                    consumed_in_slice = (end - pos) - len(decomp.unused_data)
                    pos += consumed_in_slice
                    break
                pos = end

            tail = decomp.flush(max_bytes - len(out) + 1)
            if len(out) + len(tail) > max_bytes:
                raise PipelineRejectionError(
                    f"PMTiles {section} decompressed size exceeds limit ({max_bytes} bytes) in {label!r}",
                    code="invalid_pmtiles",
                )
            out.extend(tail)
        except (zlib.error, OSError, EOFError) as exc:
            raise PipelineRejectionError(
                f"Corrupted gzip stream in PMTiles {section} of {label!r}: {exc}",
                code="invalid_pmtiles",
            ) from exc
        if not decomp.eof:
            raise PipelineRejectionError(
                f"Truncated gzip stream in PMTiles {section} of {label!r}",
                code="invalid_pmtiles",
            )
        if pos <= member_start:
            raise PipelineRejectionError(
                f"Malformed trailing data in PMTiles {section} of {label!r}",
                code="invalid_pmtiles",
            )
    return bytes(out)


def verify_pmtiles_v3_stream(
    total_len: int,
    read_slice: Callable[[int, int], bytes],
    *,
    label: str = "archive.pmtiles",
    prefetch_leaf_section: bool = False,
) -> PMTilesHeader:
    """Verify PMTiles v3 header, bounds, metadata JSON, and root/leaf directories via bounded range reads.

    Never reads the tile-data section so 300 MiB+ archives verify in ~16 KiB + bounded leaf directories.
    """
    if total_len < HEADER_SIZE:
        raise PipelineRejectionError(
            f"Invalid PMTiles v3 archive {label!r}: length {total_len} < {HEADER_SIZE} header bytes",
            code="invalid_pmtiles",
        )
    probe_len = min(total_len, ROOT_DIRECTORY_PROBE_BYTES)
    probe = read_slice(0, probe_len)
    if len(probe) < HEADER_SIZE:
        raise PipelineRejectionError(
            f"Invalid PMTiles v3 archive {label!r}: short header read ({len(probe)} bytes)",
            code="invalid_pmtiles",
        )
    try:
        header = PMTilesHeader.unpack(probe)
    except PMTilesError as exc:
        raise PipelineRejectionError(
            f"Invalid PMTiles v3 header in {label!r}: {exc}",
            code="invalid_pmtiles",
        ) from exc

    if header.spec_version != 3:
        raise PipelineRejectionError(
            f"Unsupported PMTiles spec version {header.spec_version} in {label!r}",
            code="invalid_pmtiles",
        )

    if header.internal_compression not in (Compression.NONE, Compression.GZIP):
        raise PipelineRejectionError(
            f"Unsupported PMTiles internal_compression {header.internal_compression.name!r} in {label!r}",
            code="invalid_pmtiles",
        )

    root_end = header.root_dir_offset + header.root_dir_length
    if header.root_dir_offset < HEADER_SIZE or header.root_dir_length <= 0:
        raise PipelineRejectionError(
            f"Invalid PMTiles root directory range in {label!r}",
            code="invalid_pmtiles",
        )
    if root_end > total_len or root_end > ROOT_DIRECTORY_PROBE_BYTES or root_end > len(probe):
        raise PipelineRejectionError(
            f"PMTiles root directory slice [{header.root_dir_offset}:{root_end}] out of bounds for {label!r} ({total_len} bytes)",
            code="invalid_pmtiles",
        )

    if header.metadata_length > 0:
        meta_end = header.metadata_offset + header.metadata_length
        if header.metadata_offset < HEADER_SIZE or meta_end > total_len:
            raise PipelineRejectionError(
                f"PMTiles metadata slice out of bounds in {label!r}",
                code="invalid_pmtiles",
            )
        if header.metadata_length > _MAX_PMTILES_METADATA_BYTES:
            raise PipelineRejectionError(
                f"PMTiles metadata section ({header.metadata_length} bytes) exceeds safety limit in {label!r}",
                code="invalid_pmtiles",
            )
        if meta_end <= len(probe):
            raw_meta = probe[header.metadata_offset : meta_end]
        else:
            raw_meta = read_slice(header.metadata_offset, header.metadata_length)
            if len(raw_meta) != header.metadata_length:
                raise PipelineRejectionError(
                    f"Short read on PMTiles metadata section in {label!r}",
                    code="invalid_pmtiles",
                )
        uncompressed_meta = _decompress_pmtiles_bounded(
            raw_meta,
            header.internal_compression,
            max_bytes=_MAX_PMTILES_METADATA_BYTES,
            label=label,
            section="metadata",
        )
        try:
            parsed_meta = json.loads(uncompressed_meta.decode("utf-8"))
        except (
            OSError,
            EOFError,
            zlib.error,
            UnicodeDecodeError,
            json.JSONDecodeError,
            RecursionError,
            ValueError,
        ) as exc:
            raise PipelineRejectionError(
                f"Corrupted PMTiles metadata section in {label!r}: {exc}",
                code="invalid_pmtiles",
            ) from exc
        assert_max_json_depth(
            parsed_meta,
            source=f"PMTiles metadata in {label!r}",
            code="invalid_pmtiles",
        )
        if not isinstance(parsed_meta, dict):
            raise PipelineRejectionError(
                f"PMTiles metadata JSON must be an object in {label!r}",
                code="invalid_pmtiles",
            )

    leaf_section_end = header.leaf_dirs_offset + header.leaf_dirs_length
    if header.leaf_dirs_length > 0:
        if header.leaf_dirs_offset < HEADER_SIZE or leaf_section_end > total_len:
            raise PipelineRejectionError(
                f"PMTiles leaf directory section out of bounds in {label!r}",
                code="invalid_pmtiles",
            )

    tile_section_end = header.tile_data_offset + header.tile_data_length
    if header.tile_data_length > 0:
        if header.tile_data_offset < HEADER_SIZE or tile_section_end > total_len:
            raise PipelineRejectionError(
                f"PMTiles tile data section out of bounds in {label!r}",
                code="invalid_pmtiles",
            )

    total_decompressed_dir_bytes = 0
    total_decoded_entries = 0

    def _decode_pmtiles_directory_bounded(uncompressed: bytes, *, section: str) -> list[Any]:
        nonlocal total_decoded_entries
        try:
            declared_count, _ = decode_varint(uncompressed, 0)
        except PMTilesError as exc:
            raise PipelineRejectionError(
                f"Corrupted PMTiles {section} in {label!r}: {exc}",
                code="invalid_pmtiles",
            ) from exc
        if total_decoded_entries + declared_count > _MAX_PMTILES_TOTAL_ENTRIES:
            raise PipelineRejectionError(
                f"PMTiles cumulative directory entry count exceeds safety limit ({_MAX_PMTILES_TOTAL_ENTRIES}) in {label!r}",
                code="invalid_pmtiles",
            )
        try:
            decoded = decode_directory(uncompressed, compression=Compression.NONE)
        except (PMTilesError, OSError, EOFError, zlib.error) as exc:
            raise PipelineRejectionError(
                f"Corrupted PMTiles {section} in {label!r}: {exc}",
                code="invalid_pmtiles",
            ) from exc
        if total_decoded_entries + len(decoded) > _MAX_PMTILES_TOTAL_ENTRIES:
            raise PipelineRejectionError(
                f"PMTiles cumulative directory entry count exceeds safety limit ({_MAX_PMTILES_TOTAL_ENTRIES}) in {label!r}",
                code="invalid_pmtiles",
            )
        total_decoded_entries += len(decoded)
        return decoded

    root_bytes = probe[header.root_dir_offset : root_end]
    root_budget = min(
        _MAX_PMTILES_DIRECTORY_BYTES,
        _MAX_PMTILES_TOTAL_DECOMPRESSED_DIR_BYTES - total_decompressed_dir_bytes,
    )
    uncompressed_root = _decompress_pmtiles_bounded(
        root_bytes,
        header.internal_compression,
        max_bytes=root_budget,
        label=label,
        section="root directory",
    )
    total_decompressed_dir_bytes += len(uncompressed_root)
    root_entries = _decode_pmtiles_directory_bounded(
        uncompressed_root, section="root directory"
    )
    if not root_entries:
        raise PipelineRejectionError(
            f"PMTiles root directory is empty in {label!r}",
            code="invalid_pmtiles",
        )

    def _validate_tile_pointer(entry_offset: int, entry_length: int) -> None:
        if (
            header.tile_data_length <= 0
            or header.tile_data_offset < HEADER_SIZE
            or tile_section_end > total_len
        ):
            raise PipelineRejectionError(
                f"PMTiles tile pointer requires a valid tile_data section in {label!r}",
                code="invalid_pmtiles",
            )
        t_start = header.tile_data_offset + entry_offset
        t_end = t_start + entry_length
        if (
            entry_offset < 0
            or entry_length <= 0
            or not (header.tile_data_offset <= t_start < t_end <= tile_section_end)
        ):
            raise PipelineRejectionError(
                f"PMTiles tile slice out of tile_data section bounds in {label!r}",
                code="invalid_pmtiles",
            )

    leaf_entries_visited = 0
    total_leaf_bytes_read = 0
    seen_leaf_intervals: list[tuple[int, int]] = []
    leaf_section_buf: bytes | None = None

    # Iterative DFS enforcing cycle rejection, disjoint leaf spans (anti-DAG/overlap bomb),
    # MAX_LEAF_DEPTH, cumulative decompressed bytes, and cumulative decoded entries.
    stack: list[tuple[list[Any], int, frozenset[tuple[int, int]]]] = [
        (root_entries, 0, frozenset())
    ]
    while stack:
        entries, depth, active_chain = stack.pop()
        pending_leaves: list[tuple[Any, int, int, int, tuple[int, int]]] = []
        for entry in entries:
            if entry.run_length > 0:
                _validate_tile_pointer(entry.offset, entry.length)
                continue

            next_depth = depth + 1
            if next_depth > _MAX_PMTILES_LEAF_DEPTH:
                raise PipelineRejectionError(
                    f"PMTiles leaf directory nesting exceeds maximum depth ({_MAX_PMTILES_LEAF_DEPTH}) in {label!r}",
                    code="invalid_pmtiles",
                )
            if (
                header.leaf_dirs_length <= 0
                or header.leaf_dirs_offset < HEADER_SIZE
                or leaf_section_end > total_len
            ):
                raise PipelineRejectionError(
                    f"PMTiles leaf pointer requires a valid leaf_dirs section in {label!r}",
                    code="invalid_pmtiles",
                )
            l_start = header.leaf_dirs_offset + entry.offset
            l_end = l_start + entry.length
            if (
                entry.offset < 0
                or entry.length <= 0
                or not (header.leaf_dirs_offset <= l_start < l_end <= leaf_section_end)
            ):
                raise PipelineRejectionError(
                    f"PMTiles leaf directory entry out of leaf_dirs section bounds in {label!r}",
                    code="invalid_pmtiles",
                )
            span = (l_start, l_end)
            if span in active_chain:
                raise PipelineRejectionError(
                    f"Cycle detected in PMTiles leaf directory pointers in {label!r}",
                    code="invalid_pmtiles",
                )
            insert_idx = bisect.bisect_left(seen_leaf_intervals, span)
            if (insert_idx > 0 and seen_leaf_intervals[insert_idx - 1][1] > l_start) or (
                insert_idx < len(seen_leaf_intervals)
                and seen_leaf_intervals[insert_idx][0] < l_end
            ):
                raise PipelineRejectionError(
                    f"Duplicate or overlapping PMTiles leaf directory span detected in {label!r}",
                    code="invalid_pmtiles",
                )
            if entry.length > _MAX_PMTILES_LEAF_SLICE_BYTES:
                raise PipelineRejectionError(
                    f"PMTiles leaf directory slice ({entry.length} bytes) exceeds safety limit ({_MAX_PMTILES_LEAF_SLICE_BYTES}) in {label!r}",
                    code="invalid_pmtiles",
                )
            leaf_entries_visited += 1
            if leaf_entries_visited > _MAX_PMTILES_LEAF_ENTRIES:
                raise PipelineRejectionError(
                    f"PMTiles leaf directory entry count exceeds safety limit ({_MAX_PMTILES_LEAF_ENTRIES}) in {label!r}",
                    code="invalid_pmtiles",
                )
            total_leaf_bytes_read += entry.length
            if total_leaf_bytes_read > _MAX_PMTILES_TOTAL_LEAF_BYTES:
                raise PipelineRejectionError(
                    f"PMTiles cumulative leaf directory bytes ({total_leaf_bytes_read}) exceed safety limit ({_MAX_PMTILES_TOTAL_LEAF_BYTES}) in {label!r}",
                    code="invalid_pmtiles",
                )
            seen_leaf_intervals.insert(insert_idx, span)
            pending_leaves.append((entry, next_depth, l_start, l_end, span))

        for entry, next_depth, l_start, l_end, span in pending_leaves:
            remaining_decompressed_budget = (
                _MAX_PMTILES_TOTAL_DECOMPRESSED_DIR_BYTES - total_decompressed_dir_bytes
            )
            if remaining_decompressed_budget <= 0:
                raise PipelineRejectionError(
                    f"PMTiles cumulative decompressed directory bytes exceed safety limit ({_MAX_PMTILES_TOTAL_DECOMPRESSED_DIR_BYTES}) in {label!r}",
                    code="invalid_pmtiles",
                )

            if l_end <= len(probe):
                leaf_raw = probe[l_start:l_end]
            elif (
                prefetch_leaf_section
                and header.leaf_dirs_length <= _MAX_PMTILES_TOTAL_LEAF_BYTES
            ):
                if leaf_section_buf is None:
                    leaf_section_buf = read_slice(
                        header.leaf_dirs_offset, header.leaf_dirs_length
                    )
                    if len(leaf_section_buf) != header.leaf_dirs_length:
                        raise PipelineRejectionError(
                            f"Short read on PMTiles leaf directory section in {label!r}",
                            code="invalid_pmtiles",
                        )
                leaf_raw = leaf_section_buf[entry.offset : entry.offset + entry.length]
            else:
                leaf_raw = read_slice(l_start, entry.length)
                if len(leaf_raw) != entry.length:
                    raise PipelineRejectionError(
                        f"Short read on PMTiles leaf directory slice in {label!r}",
                        code="invalid_pmtiles",
                    )

            leaf_budget = min(_MAX_PMTILES_DIRECTORY_BYTES, remaining_decompressed_budget)
            uncompressed_leaf = _decompress_pmtiles_bounded(
                leaf_raw,
                header.internal_compression,
                max_bytes=leaf_budget,
                label=label,
                section="leaf directory",
            )
            total_decompressed_dir_bytes += len(uncompressed_leaf)
            leaf_entries = _decode_pmtiles_directory_bounded(
                uncompressed_leaf, section="leaf directory"
            )
            if not leaf_entries:
                raise PipelineRejectionError(
                    f"PMTiles leaf directory is empty in {label!r}",
                    code="invalid_pmtiles",
                )
            stack.append((leaf_entries, next_depth, active_chain | {span}))

    return header


def verify_pmtiles_v3_bytes(data: bytes, *, label: str = "archive.pmtiles") -> PMTilesHeader:
    """Strictly verify an in-memory PMTiles v3 archive."""
    return verify_pmtiles_v3_stream(
        len(data),
        lambda off, ln: data[off : off + ln],
        label=label,
    )


def verify_pmtiles_v3_local_file(
    root: Path,
    rel_key: str,
    *,
    label: str | None = None,
) -> PMTilesHeader:
    """Verify a local PMTiles v3 file via bounded pread/seek slices without buffering full file."""
    target = safe_join_relative(root, rel_key)
    display = label or rel_key
    flags = os.O_RDONLY | _O_NOFOLLOW
    try:
        fd = os.open(target, flags)
    except FileNotFoundError as exc:
        raise PipelineRejectionError(f"Missing PMTiles file {display!r}", code="missing_file") from exc
    except OSError as exc:
        if exc.errno == errno.ELOOP:
            raise PipelineRejectionError(
                f"Refusing symlink for PMTiles file {display!r}", code="symlink_rejected"
            ) from exc
        raise PipelineRejectionError(
            f"Unable to open PMTiles file {display!r}: {exc.strerror or type(exc).__name__}",
            code="io_error",
        ) from exc

    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise PipelineRejectionError(
                f"PMTiles target {display!r} is not a regular file",
                code="invalid_file_type",
            )
        with os.fdopen(fd, "rb") as handle:
            fd = -1

            def _read_slice(offset: int, length: int) -> bytes:
                handle.seek(offset)
                return handle.read(length)

            return verify_pmtiles_v3_stream(st.st_size, _read_slice, label=display)
    finally:
        if fd != -1:
            try:
                os.close(fd)
            except OSError:
                pass


def verify_pmtiles_v3_s3_object(
    store: ScopedObjectStore,
    key: str,
    total_size: int,
    *,
    label: str | None = None,
) -> PMTilesHeader:
    """Verify an S3 PMTiles v3 object via bounded Range GET slices without buffering full object."""
    display = label or key

    def _read_slice(offset: int, length: int) -> bytes:
        if length <= 0:
            return b""
        resp = store.get_object(key, byte_range=(offset, offset + length - 1))
        return resp.body

    return verify_pmtiles_v3_stream(
        total_size,
        _read_slice,
        label=display,
        prefetch_leaf_section=True,
    )


def read_local_directory_bytes(
    root: Path | None,
    *,
    restricted_dir: Path | str | None = None,
) -> int:
    """Sum total bytes of all regular non-symlink files inside a local storage directory."""
    if root is None or not root.is_dir():
        return 0
    restricted_guard = resolve_restricted_dir_guard(restricted_dir)
    if restricted_guard is not None and path_is_inside_directory(root, restricted_guard):
        return 0
    total = 0
    for dirpath, dirnames, filenames in os.walk(root, topdown=True, followlinks=False):
        cur_dir = Path(dirpath)
        if restricted_guard is not None and path_is_inside_directory(cur_dir, restricted_guard):
            dirnames[:] = []
            continue
        dirnames[:] = sorted(
            d
            for d in dirnames
            if not d.startswith(".")
            and (
                restricted_guard is None
                or not path_is_inside_directory(cur_dir / d, restricted_guard)
            )
        )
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
            if stat.S_ISREG(st.st_mode) and not stat.S_ISLNK(st.st_mode):
                total += st.st_size
    return total


def read_s3_bucket_bytes(store: ObjectStore) -> int | None:
    """Sum total object bytes via paginated ListObjectsV2, returning None if LIST is unauthorized."""
    try:
        return sum(obj.size for obj in iter_all_objects(store, ""))
    except StorageError:
        return None
