"""Core ObjectStore protocol, ScopedObjectStore enforcement, and retention policy."""

from __future__ import annotations

import hashlib
import threading
from collections.abc import Callable, Iterable, Iterator, Mapping
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Any, Protocol, runtime_checkable

from maps.storage.errors import StorageError, StoragePermissionError
from maps.storage.keys import (
    BucketZone,
    content_type_for_filename,
    is_immutable_published_key,
    published_current_pointer_key,
    validate_edition,
    validate_key_for_zone,
    validate_prefix_for_zone,
)
from maps.storage.policy import PrincipalRole, StorageOperation, is_operation_allowed


def normalize_strong_etag(etag: str | None) -> str:
    """Normalize an ETag to RFC 9110 strong quoted form ("<token>")."""
    if etag is None:
        return ""
    raw = str(etag).strip()
    if not raw:
        return ""
    if raw.startswith(("W/", "w/")):
        raw = raw[2:].strip()
    if len(raw) >= 2 and raw[0] == '"' and raw[-1] == '"':
        inner = raw[1:-1]
    else:
        inner = raw
    if not inner:
        return ""
    return f'"{inner}"'


def _split_etag_list(header_value: str) -> list[str]:
    """Split a comma-separated ETag header value without splitting inside quotes."""
    tokens: list[str] = []
    current: list[str] = []
    in_quotes = False
    for ch in header_value:
        if ch == '"':
            in_quotes = not in_quotes
            current.append(ch)
        elif ch == "," and not in_quotes:
            token = "".join(current).strip()
            if token:
                tokens.append(token)
            current = []
        else:
            current.append(ch)
    tail = "".join(current).strip()
    if tail:
        tokens.append(tail)
    return tokens


def if_none_match_matches(header_value: str | None, current_etag: str) -> bool:
    """RFC 9110 §13.1.2 weak comparison for If-None-Match."""
    if not header_value:
        return False
    stripped = header_value.strip()
    if stripped == "*":
        return True
    target = normalize_strong_etag(current_etag)
    if not target:
        return False
    for token in _split_etag_list(stripped):
        if token == "*":
            return True
        if normalize_strong_etag(token) == target:
            return True
    return False


def if_match_matches(header_value: str | None, current_etag: str) -> bool:
    """RFC 9110 §13.1.1 strong comparison for If-Match."""
    if not header_value:
        return False
    stripped = header_value.strip()
    if stripped == "*":
        return True
    target = normalize_strong_etag(current_etag)
    if not target:
        return False
    for token in _split_etag_list(stripped):
        if token == "*":
            return True
        if token.startswith(("W/", "w/")):
            continue
        if normalize_strong_etag(token) == target:
            return True
    return False


@dataclass(frozen=True)
class ObjectMetadata:
    """Metadata describing a stored object."""

    key: str
    size: int
    etag: str
    content_type: str
    last_modified: str
    metadata: Mapping[str, str] = field(default_factory=lambda: MappingProxyType({}))

    def __post_init__(self) -> None:
        normalized_meta = {
            str(k).strip().lower(): str(v) for k, v in self.metadata.items()
        }
        object.__setattr__(self, "etag", normalize_strong_etag(self.etag))
        object.__setattr__(self, "metadata", MappingProxyType(normalized_meta))


@dataclass(frozen=True)
class ObjectResponse:
    """Materialized object payload and response metadata."""

    metadata: ObjectMetadata
    body: bytes
    status: int = 200
    content_range: str | None = None
    total_size: int | None = None


class ByteStream:
    """Streaming byte response ensuring bounded chunk reads and deterministic cleanup."""

    def __init__(
        self,
        *,
        metadata: ObjectMetadata,
        status: int,
        content_length: int,
        chunks: Iterator[bytes],
        close_callback: Callable[[], None],
        content_range: str | None = None,
        total_size: int | None = None,
        on_chunk: Callable[[int], None] | None = None,
    ) -> None:
        self.metadata = metadata
        self.status = status
        self.content_length = content_length
        self.content_range = content_range
        self.total_size = metadata.size if total_size is None else total_size
        self._chunks = chunks
        self._close_callback = close_callback
        self._on_chunk = on_chunk
        self._closed = False
        self._bytes_yielded = 0

    @property
    def bytes_yielded(self) -> int:
        return self._bytes_yielded

    @property
    def closed(self) -> bool:
        return self._closed

    def __enter__(self) -> ByteStream:
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.close()

    def __iter__(self) -> Iterator[bytes]:
        try:
            for chunk in self._chunks:
                if not chunk:
                    continue
                n = len(chunk)
                self._bytes_yielded += n
                if self._on_chunk is not None:
                    self._on_chunk(n)
                yield chunk
        finally:
            self.close()

    def read_all(self) -> bytes:
        """Consume the stream and return all bytes, closing the underlying handle."""
        with self:
            return b"".join(self)

    def close(self) -> None:
        """Idempotently close the underlying stream resource."""
        if not self._closed:
            self._closed = True
            self._close_callback()


@dataclass(frozen=True)
class ListObjectsResult:
    """Paginated S3 ListObjectsV2 result."""

    keys: tuple[ObjectMetadata, ...] = ()
    is_truncated: bool = False
    next_continuation_token: str | None = None

    @property
    def key_names(self) -> list[str]:
        return [item.key for item in self.keys]


@runtime_checkable
class ObjectStore(Protocol):
    """Protocol implemented by S3V4Client, FilesystemObjectStore, and ScopedObjectStore."""

    def head_object(self, key: str) -> ObjectMetadata: ...

    def get_object(
        self,
        key: str,
        *,
        byte_range: tuple[int, int] | None = None,
        if_none_match: str | None = None,
    ) -> ObjectResponse: ...

    def open_range(
        self,
        key: str,
        start: int,
        end: int,
        *,
        chunk_size: int = 65536,
        if_none_match: str | None = None,
    ) -> ByteStream: ...

    def open_full(
        self,
        key: str,
        *,
        chunk_size: int = 65536,
        if_none_match: str | None = None,
    ) -> ByteStream: ...

    def put_object(
        self,
        key: str,
        data: bytes,
        *,
        content_type: str = "application/octet-stream",
        metadata: Mapping[str, str] | None = None,
        if_match: str | None = None,
        if_none_match: str | None = None,
    ) -> ObjectMetadata: ...

    def delete_object(self, key: str) -> None: ...

    def list_objects(
        self,
        prefix: str = "",
        *,
        max_keys: int = 1000,
        continuation_token: str | None = None,
    ) -> ListObjectsResult: ...


class ScopedObjectStore:
    """Role- and zone-scoped wrapper enforcing ROLE_POLICY and key grammar before I/O."""

    def __init__(
        self,
        backend: ObjectStore,
        *,
        role: PrincipalRole,
        zone: BucketZone,
        allow_retention_delete: bool = False,
    ) -> None:
        if not isinstance(role, PrincipalRole):
            raise ValueError(f"Invalid role: {role!r}")
        if not isinstance(zone, BucketZone):
            raise ValueError(f"Invalid zone: {zone!r}")
        self._backend = backend
        self._role = role
        self._zone = zone
        self._allow_retention_delete = bool(allow_retention_delete)
        self._lock = threading.Lock()
        self._bytes_read = 0
        self._bytes_written = 0
        self._range_requests = 0
        self._full_requests = 0
        self._head_requests = 0

    @property
    def role(self) -> PrincipalRole:
        return self._role

    @property
    def zone(self) -> BucketZone:
        return self._zone

    @property
    def allow_retention_delete(self) -> bool:
        return self._allow_retention_delete

    @property
    def bytes_read(self) -> int:
        with self._lock:
            return self._bytes_read

    @property
    def bytes_written(self) -> int:
        with self._lock:
            return self._bytes_written

    @property
    def range_requests(self) -> int:
        with self._lock:
            return self._range_requests

    @property
    def full_requests(self) -> int:
        with self._lock:
            return self._full_requests

    @property
    def head_requests(self) -> int:
        with self._lock:
            return self._head_requests

    def stats_snapshot(self) -> dict[str, int]:
        """Return a thread-safe snapshot of read/write instrumentation counters."""
        with self._lock:
            return {
                "bytes_read": self._bytes_read,
                "bytes_written": self._bytes_written,
                "range_requests": self._range_requests,
                "full_requests": self._full_requests,
                "head_requests": self._head_requests,
            }

    def _record_read_bytes(self, n: int) -> None:
        if n > 0:
            with self._lock:
                self._bytes_read += n

    def _authorize(self, op: StorageOperation) -> None:
        if not is_operation_allowed(
            self._role,
            self._zone,
            op,
            allow_retention_delete=self._allow_retention_delete,
        ):
            raise StoragePermissionError(
                f"Role {self._role.value!r} is not permitted to perform "
                f"{op.value} on zone {self._zone.value!r}",
                code="AccessDenied",
                status=403,
            )

    def _wrap_stream(self, stream: ByteStream) -> ByteStream:
        def _iter_wrapped() -> Iterator[bytes]:
            with stream:
                for chunk in stream:
                    yield chunk

        return ByteStream(
            metadata=stream.metadata,
            status=stream.status,
            content_length=stream.content_length,
            chunks=_iter_wrapped(),
            close_callback=stream.close,
            content_range=stream.content_range,
            total_size=stream.total_size,
            on_chunk=self._record_read_bytes,
        )

    def head_object(self, key: str) -> ObjectMetadata:
        self._authorize(StorageOperation.HEAD)
        validated_key = validate_key_for_zone(self._zone, key)
        meta = self._backend.head_object(validated_key)
        with self._lock:
            self._head_requests += 1
        return meta

    def get_object(
        self,
        key: str,
        *,
        byte_range: tuple[int, int] | None = None,
        if_none_match: str | None = None,
    ) -> ObjectResponse:
        self._authorize(StorageOperation.GET)
        validated_key = validate_key_for_zone(self._zone, key)
        if byte_range is not None:
            start, end = byte_range
            if start < 0 or end < start:
                raise ValueError(f"Invalid byte_range: {byte_range!r}")
        response = self._backend.get_object(
            validated_key,
            byte_range=byte_range,
            if_none_match=if_none_match,
        )
        with self._lock:
            self._bytes_read += len(response.body)
            if byte_range is not None:
                self._range_requests += 1
            else:
                self._full_requests += 1
        return response

    def open_range(
        self,
        key: str,
        start: int,
        end: int,
        *,
        chunk_size: int = 65536,
        if_none_match: str | None = None,
    ) -> ByteStream:
        self._authorize(StorageOperation.GET)
        validated_key = validate_key_for_zone(self._zone, key)
        if start < 0 or end < start:
            raise ValueError(f"Invalid byte range ({start}, {end})")
        if chunk_size <= 0:
            raise ValueError(f"chunk_size must be positive: {chunk_size!r}")
        stream = self._backend.open_range(
            validated_key,
            start,
            end,
            chunk_size=chunk_size,
            if_none_match=if_none_match,
        )
        with self._lock:
            self._range_requests += 1
        return self._wrap_stream(stream)

    def open_full(
        self,
        key: str,
        *,
        chunk_size: int = 65536,
        if_none_match: str | None = None,
    ) -> ByteStream:
        self._authorize(StorageOperation.GET)
        validated_key = validate_key_for_zone(self._zone, key)
        if chunk_size <= 0:
            raise ValueError(f"chunk_size must be positive: {chunk_size!r}")
        stream = self._backend.open_full(
            validated_key,
            chunk_size=chunk_size,
            if_none_match=if_none_match,
        )
        with self._lock:
            self._full_requests += 1
        return self._wrap_stream(stream)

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
        self._authorize(StorageOperation.PUT)
        validated_key = validate_key_for_zone(self._zone, key)
        if (
            self._zone is BucketZone.PUBLISHED
            and is_immutable_published_key(validated_key)
            and (if_none_match is None or if_none_match.strip() != "*" or if_match is not None)
        ):
            raise StoragePermissionError(
                f"Immutable published key {validated_key!r} requires if_none_match='*' "
                "(or use put_immutable()) to prevent overwrite",
                code="AccessDenied",
                status=403,
            )
        meta = self._backend.put_object(
            validated_key,
            data,
            content_type=content_type,
            metadata=metadata,
            if_match=if_match,
            if_none_match=if_none_match,
        )
        with self._lock:
            self._bytes_written += len(data)
        return meta

    def put_immutable(
        self,
        key: str,
        data: bytes,
        *,
        content_type: str | None = None,
        metadata: Mapping[str, str] | None = None,
    ) -> ObjectMetadata:
        """Write an immutable edition object with If-None-Match: * and SHA-256 verification."""
        self._authorize(StorageOperation.PUT)
        validated_key = validate_key_for_zone(self._zone, key)
        if self._zone is BucketZone.PUBLISHED and not is_immutable_published_key(validated_key):
            raise ValueError(
                f"Key {validated_key!r} is mutable and cannot be written with put_immutable"
            )
        digest = hashlib.sha256(data).hexdigest()
        merged_meta: dict[str, str] = {}
        if metadata:
            for k, v in metadata.items():
                lk = str(k).strip().lower()
                if lk == "sha256" and str(v).strip().lower() != digest:
                    raise ValueError(
                        f"Supplied sha256 metadata {v!r} does not match computed digest {digest!r}"
                    )
                merged_meta[lk] = str(v)
        merged_meta["sha256"] = digest
        resolved_content_type = content_type or content_type_for_filename(
            validated_key.rsplit("/", 1)[-1]
        )
        meta = self._backend.put_object(
            validated_key,
            data,
            content_type=resolved_content_type,
            metadata=merged_meta,
            if_none_match="*",
        )
        returned_sha = meta.metadata.get("sha256")
        if returned_sha is not None and returned_sha.lower() != digest:
            raise StorageError(
                f"Backend returned mismatched sha256 metadata for {validated_key!r}"
            )
        if meta.size != len(data):
            raise StorageError(
                f"Backend reported size {meta.size} != uploaded {len(data)} for {validated_key!r}"
            )
        with self._lock:
            self._bytes_written += len(data)
        return meta

    def delete_object(self, key: str) -> None:
        self._authorize(StorageOperation.DELETE)
        validated_key = validate_key_for_zone(self._zone, key)
        if (
            self._role is PrincipalRole.BUILDER
            and self._zone is BucketZone.PUBLISHED
            and validated_key == published_current_pointer_key()
        ):
            raise StoragePermissionError(
                "Builder retention delete must not remove live pointer 'manifests/current.json'",
                code="AccessDenied",
                status=403,
            )
        self._backend.delete_object(validated_key)

    def list_objects(
        self,
        prefix: str = "",
        *,
        max_keys: int = 1000,
        continuation_token: str | None = None,
    ) -> ListObjectsResult:
        self._authorize(StorageOperation.LIST)
        validated_prefix = validate_prefix_for_zone(self._zone, prefix)
        if max_keys <= 0:
            raise ValueError(f"max_keys must be positive: {max_keys!r}")
        return self._backend.list_objects(
            validated_prefix,
            max_keys=max_keys,
            continuation_token=continuation_token,
        )


@dataclass(frozen=True)
class RetentionPolicy:
    """Retention parameters for candidate lifecycle and published edition pruning."""

    candidate_expiry_days: int = 14
    tmp_expiry_days: int = 3
    min_published_editions: int = 3
    protected_editions: frozenset[str] = frozenset()

    def __post_init__(self) -> None:
        if self.candidate_expiry_days < 1:
            raise ValueError("candidate_expiry_days must be >= 1")
        if self.tmp_expiry_days < 1:
            raise ValueError("tmp_expiry_days must be >= 1")
        if self.min_published_editions < 1:
            raise ValueError("min_published_editions must be >= 1")
        validated = frozenset(validate_edition(ed) for ed in self.protected_editions)
        object.__setattr__(self, "protected_editions", validated)


def edition_sort_key(edition: str) -> tuple[str, int]:
    """Chronological sort key for YYYY-MM-DD.N edition identifiers."""
    validated = validate_edition(edition)
    date_part, rev_part = validated.split(".")
    return date_part, int(rev_part)


def select_prunable_editions(
    all_editions: Iterable[str],
    active_edition: str,
    policy: RetentionPolicy,
) -> list[str]:
    """Return oldest-first editions eligible for pruning without touching active/protected/newest-N."""
    active = validate_edition(active_edition)
    unique_editions = sorted({validate_edition(ed) for ed in all_editions}, key=edition_sort_key)
    newest_keep = set(unique_editions[-policy.min_published_editions :])
    keep = newest_keep | {active} | set(policy.protected_editions)
    return [ed for ed in unique_editions if ed not in keep]
