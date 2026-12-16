"""Genuine authenticating local S3v4 HTTP server for deterministic tests and local dev."""

from __future__ import annotations

import re
import threading
import xml.etree.ElementTree as ET
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import MappingProxyType
from typing import Any
from urllib.parse import parse_qsl, unquote, urlsplit

from maps.storage.errors import (
    NotModifiedError,
    ObjectNotFoundError,
    PreconditionFailedError,
    RangeNotSatisfiableError,
    StorageError,
    StoragePermissionError,
    redact_secrets,
)
from maps.storage.fs_store import FilesystemObjectStore
from maps.storage.keys import BucketZone
from maps.storage.sigv4 import SigV4AuthError, verify_s3_request

_BUCKET_NAME_RE = re.compile(r"\A[a-z0-9][a-z0-9-]{1,61}[a-z0-9]\Z", re.ASCII)
_SINGLE_RANGE_RE = re.compile(r"\Abytes=([0-9]*)-([0-9]*)\Z", re.ASCII)
_S3_XMLNS = "http://s3.amazonaws.com/doc/2006-03-01/"


def _parse_single_http_range(header: str, total_size: int) -> tuple[int, int]:
    """Parse RFC 9110 single-range header; reject multi-range or invalid specs with 416."""
    trimmed = header.strip()
    if "," in trimmed:
        raise RangeNotSatisfiableError(
            "Multiple byte ranges are not supported", total_size=total_size
        )
    match = _SINGLE_RANGE_RE.match(trimmed)
    if not match:
        raise RangeNotSatisfiableError(
            f"Malformed Range header: {trimmed!r}", total_size=total_size
        )
    start_str, end_str = match.group(1), match.group(2)
    if not start_str and not end_str:
        raise RangeNotSatisfiableError("Empty byte range", total_size=total_size)
    if total_size <= 0:
        raise RangeNotSatisfiableError(
            "Cannot satisfy range on zero-byte object", total_size=0
        )

    if not start_str:
        suffix = int(end_str)
        if suffix <= 0:
            raise RangeNotSatisfiableError(
                "Zero-length suffix range is invalid", total_size=total_size
            )
        start = max(0, total_size - suffix)
        return start, total_size - 1

    start = int(start_str)
    if start >= total_size:
        raise RangeNotSatisfiableError(
            f"Range start {start} >= object size {total_size}", total_size=total_size
        )
    if not end_str:
        return start, total_size - 1

    end = int(end_str)
    if end < start:
        raise RangeNotSatisfiableError(
            f"Range end {end} < start {start}", total_size=total_size
        )
    return start, min(end, total_size - 1)


def _error_xml(code: str, message: str, resource: str = "") -> bytes:
    root = ET.Element("Error")
    ET.SubElement(root, "Code").text = code
    ET.SubElement(root, "Message").text = message
    if resource:
        ET.SubElement(root, "Resource").text = resource
    return b'<?xml version="1.0" encoding="UTF-8"?>' + ET.tostring(
        root, encoding="utf-8"
    )


def _list_bucket_xml(
    bucket: str,
    prefix: str,
    max_keys: int,
    result_keys: Iterable[Any],
    *,
    is_truncated: bool,
    next_continuation_token: str | None,
) -> bytes:
    root = ET.Element("ListBucketResult", {"xmlns": _S3_XMLNS})
    ET.SubElement(root, "Name").text = bucket
    ET.SubElement(root, "Prefix").text = prefix
    key_list = list(result_keys)
    ET.SubElement(root, "KeyCount").text = str(len(key_list))
    ET.SubElement(root, "MaxKeys").text = str(max_keys)
    ET.SubElement(root, "IsTruncated").text = "true" if is_truncated else "false"
    if next_continuation_token:
        ET.SubElement(root, "NextContinuationToken").text = next_continuation_token
    for obj in key_list:
        item = ET.SubElement(root, "Contents")
        ET.SubElement(item, "Key").text = obj.key
        ET.SubElement(item, "LastModified").text = obj.last_modified
        ET.SubElement(item, "ETag").text = obj.etag
        ET.SubElement(item, "Size").text = str(obj.size)
        ET.SubElement(item, "StorageClass").text = "STANDARD"
    return b'<?xml version="1.0" encoding="UTF-8"?>' + ET.tostring(
        root, encoding="utf-8"
    )


@dataclass(frozen=True)
class Principal:
    """Registered S3v4 principal with explicit per-bucket S3 action permissions."""

    access_key_id: str
    secret_access_key: str
    permissions: Mapping[str, frozenset[str]]

    def __post_init__(self) -> None:
        frozen_perms = {
            str(bucket): frozenset(actions)
            for bucket, actions in self.permissions.items()
        }
        object.__setattr__(self, "permissions", MappingProxyType(frozen_perms))

    def __repr__(self) -> str:
        return (
            f"Principal(access_key_id='[REDACTED]', secret_access_key='[REDACTED]', "
            f"buckets={sorted(self.permissions.keys())!r})"
        )


class CredentialRegistry:
    """Thread-safe principal registry supporting atomic live credential rotation."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._principals: dict[str, Principal] = {}

    def add_principal(self, principal: Principal) -> Principal:
        with self._lock:
            self._principals[principal.access_key_id] = principal
            return principal

    def remove_principal(self, access_key_id: str) -> None:
        with self._lock:
            self._principals.pop(access_key_id, None)

    def lookup_secret(self, access_key_id: str) -> str | None:
        with self._lock:
            principal = self._principals.get(access_key_id)
            return None if principal is None else principal.secret_access_key

    def is_allowed(self, access_key_id: str, bucket: str, action: str) -> bool:
        with self._lock:
            principal = self._principals.get(access_key_id)
            if principal is None:
                return False
            return action in principal.permissions.get(bucket, frozenset())

    def rotate_principal(
        self,
        old_access_key_id: str,
        new_access_key_id: str,
        new_secret_access_key: str,
    ) -> Principal:
        """Atomically revoke old_access_key_id and install new credentials with identical permissions."""
        with self._lock:
            existing = self._principals.get(old_access_key_id)
            if existing is None:
                raise KeyError("Unknown access_key_id for rotation")
            if new_access_key_id != old_access_key_id and new_access_key_id in self._principals:
                raise ValueError("Target access_key_id is already registered")
            del self._principals[old_access_key_id]
            rotated = Principal(
                access_key_id=new_access_key_id,
                secret_access_key=new_secret_access_key,
                permissions=existing.permissions,
            )
            self._principals[new_access_key_id] = rotated
            return rotated


class ServerMetrics:
    """Thread-safe transfer and authorization counters for LocalS3V4Server."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._requests_by_action: dict[str, int] = {}
        self._denied_count = 0
        self._bytes_uploaded = 0
        self._bytes_downloaded = 0
        self._range_requests = 0

    def record_action(self, action: str) -> None:
        with self._lock:
            self._requests_by_action[action] = self._requests_by_action.get(action, 0) + 1

    def record_denied(self) -> None:
        with self._lock:
            self._denied_count += 1

    def record_uploaded(self, n: int) -> None:
        with self._lock:
            self._bytes_uploaded += n

    def record_downloaded(self, n: int, *, is_range: bool = False) -> None:
        with self._lock:
            self._bytes_downloaded += n
            if is_range:
                self._range_requests += 1

    @property
    def requests_by_action(self) -> dict[str, int]:
        with self._lock:
            return dict(self._requests_by_action)

    @property
    def denied_count(self) -> int:
        with self._lock:
            return self._denied_count

    @property
    def bytes_uploaded(self) -> int:
        with self._lock:
            return self._bytes_uploaded

    @property
    def bytes_downloaded(self) -> int:
        with self._lock:
            return self._bytes_downloaded

    @property
    def range_requests(self) -> int:
        with self._lock:
            return self._range_requests

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            return {
                "requests_by_action": dict(self._requests_by_action),
                "denied_count": self._denied_count,
                "bytes_uploaded": self._bytes_uploaded,
                "bytes_downloaded": self._bytes_downloaded,
                "range_requests": self._range_requests,
            }


class _S3ThreadingHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, server_address: tuple[str, int], handler_cls, owner: LocalS3V4Server):
        self.owner = owner
        super().__init__(server_address, handler_cls)


class _S3RequestHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        # Suppress default stderr logging to prevent credential leakage and test noise.
        return

    def _send_xml_error(
        self,
        status: int,
        code: str,
        message: str,
        *,
        extra_headers: Mapping[str, str] | None = None,
    ) -> None:
        body = b"" if self.command == "HEAD" else _error_xml(code, message)
        self.send_response(status)
        self.send_header("Content-Type", "application/xml")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Connection", "close")
        if extra_headers:
            for k, v in extra_headers.items():
                self.send_header(k, v)
        self.end_headers()
        if body:
            self.wfile.write(body)
        self.close_connection = True

    def _read_request_body(self) -> bytes:
        raw_len = self.headers.get("Content-Length")
        if not raw_len:
            return b""
        stripped = raw_len.strip()
        if not (stripped.isascii() and stripped.isdigit()):
            raise ValueError("Invalid Content-Length header")
        length = int(stripped)
        if length == 0:
            return b""
        return self.rfile.read(length)

    def _handle_any(self) -> None:
        owner: LocalS3V4Server = self.server.owner  # type: ignore[attr-defined]
        try:
            body = self._read_request_body()
        except ValueError as exc:
            self._send_xml_error(400, "InvalidRequest", str(exc))
            return
        parsed = urlsplit(self.path)
        raw_path = parsed.path or "/"
        query_pairs = parse_qsl(parsed.query, keep_blank_values=True)
        query_map = dict(query_pairs)
        req_headers = {k.lower(): v for k, v in self.headers.items()}

        # 1. Authenticate every request using SigV4 (reject anonymous & tampered requests).
        try:
            access_key_id = verify_s3_request(
                self.command,
                raw_path,
                query_pairs,
                req_headers,
                body,
                lookup_secret=owner.registry.lookup_secret,
                expected_region=owner.region,
                max_clock_skew_seconds=owner.max_clock_skew_seconds,
            )
        except SigV4AuthError as exc:
            owner.metrics.record_denied()
            self._send_xml_error(403, exc.code or "AccessDenied", str(exc))
            return

        # 2. Resolve bucket + key (supporting both virtual-hosted and path-style).
        bucket_name, object_key = owner.resolve_bucket_and_key(
            req_headers.get("host", ""), raw_path
        )
        if not bucket_name:
            owner.metrics.record_denied()
            self._send_xml_error(403, "AccessDenied", "Access Denied")
            return

        # 3. Map HTTP method + path/query to canonical S3 action.
        method = self.command.upper()
        if method == "GET":
            if query_map.get("list-type") == "2" or object_key == "":
                action = "ListBucket"
            else:
                action = "GetObject"
        elif method == "HEAD":
            action = "ListBucket" if object_key == "" else "HeadObject"
        elif method == "PUT":
            if not object_key:
                self._send_xml_error(400, "InvalidRequest", "Object key is required for PUT")
                return
            action = "PutObject"
        elif method == "DELETE":
            if not object_key:
                self._send_xml_error(400, "InvalidRequest", "Object key is required for DELETE")
                return
            action = "DeleteObject"
        else:
            self._send_xml_error(405, "MethodNotAllowed", f"Method {method} not allowed")
            return

        # 4. Enforce per-principal per-bucket ACL BEFORE exposing bucket existence.
        if not owner.registry.is_allowed(access_key_id, bucket_name, action):
            owner.metrics.record_denied()
            self._send_xml_error(403, "AccessDenied", "Access Denied")
            return

        store = owner.get_bucket_store(bucket_name)
        if store is None:
            self._send_xml_error(404, "NoSuchBucket", f"Bucket not found: {bucket_name}")
            return

        owner.metrics.record_action(action)

        # 5. Dispatch operation against the bucket's FilesystemObjectStore.
        try:
            if action == "ListBucket":
                self._do_list(store, bucket_name, query_map)
            elif action == "HeadObject":
                self._do_head(store, object_key)
            elif action == "GetObject":
                self._do_get(store, object_key, req_headers, owner)
            elif action == "PutObject":
                self._do_put(store, object_key, req_headers, body, owner)
            elif action == "DeleteObject":
                store.delete_object(object_key)
                self.send_response(204)
                self.send_header("Content-Length", "0")
                self.send_header("Connection", "close")
                self.end_headers()
                self.close_connection = True
        except NotModifiedError as exc:
            self.send_response(304)
            if exc.etag:
                self.send_header("ETag", exc.etag)
            self.send_header("Connection", "close")
            self.end_headers()
            self.close_connection = True
        except ObjectNotFoundError as exc:
            self._send_xml_error(404, exc.code or "NoSuchKey", str(exc))
        except PreconditionFailedError as exc:
            self._send_xml_error(412, exc.code or "PreconditionFailed", str(exc))
        except RangeNotSatisfiableError as exc:
            extra = (
                {"Content-Range": f"bytes */{exc.total_size}"}
                if exc.total_size is not None
                else None
            )
            self._send_xml_error(
                416, exc.code or "InvalidRange", str(exc), extra_headers=extra
            )
        except StoragePermissionError as exc:
            owner.metrics.record_denied()
            self._send_xml_error(403, exc.code or "AccessDenied", str(exc))
        except StorageError as exc:
            status = exc.status if isinstance(exc.status, int) and 400 <= exc.status <= 599 else 400
            self._send_xml_error(status, exc.code or "InvalidArgument", str(exc))
        except ValueError as exc:
            self._send_xml_error(400, "InvalidArgument", str(exc))
        except (BrokenPipeError, ConnectionResetError):
            self.close_connection = True
        except OSError as exc:
            self._send_xml_error(500, "InternalError", redact_secrets(str(exc)))

    def _do_list(
        self,
        store: FilesystemObjectStore,
        bucket_name: str,
        query_map: Mapping[str, str],
    ) -> None:
        prefix = query_map.get("prefix", "")
        raw_max = query_map.get("max-keys", "1000").strip()
        if not (raw_max.isascii() and raw_max.isdigit()):
            self._send_xml_error(400, "InvalidArgument", "Invalid max-keys parameter")
            return
        max_keys = max(1, min(1000, int(raw_max)))
        token = query_map.get("continuation-token") or None
        listing = store.list_objects(
            prefix=prefix, max_keys=max_keys, continuation_token=token
        )
        xml_body = _list_bucket_xml(
            bucket_name,
            prefix,
            max_keys,
            listing.keys,
            is_truncated=listing.is_truncated,
            next_continuation_token=listing.next_continuation_token,
        )
        self.send_response(200)
        self.send_header("Content-Type", "application/xml")
        self.send_header("Content-Length", str(len(xml_body)))
        self.send_header("Connection", "close")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(xml_body)
        self.close_connection = True

    def _do_head(self, store: FilesystemObjectStore, key: str) -> None:
        meta = store.head_object(key)
        self.send_response(200)
        self.send_header("Content-Type", meta.content_type)
        self.send_header("Content-Length", str(meta.size))
        self.send_header("ETag", meta.etag)
        self.send_header("Accept-Ranges", "bytes")
        if meta.last_modified:
            self.send_header("Last-Modified", meta.last_modified)
        for mk, mv in meta.metadata.items():
            self.send_header(f"x-amz-meta-{mk}", mv)
        self.send_header("Connection", "close")
        self.end_headers()
        self.close_connection = True

    def _do_get(
        self,
        store: FilesystemObjectStore,
        key: str,
        req_headers: Mapping[str, str],
        owner: LocalS3V4Server,
    ) -> None:
        if_none_match = req_headers.get("if-none-match")
        range_header = req_headers.get("range")
        if range_header is not None:
            meta = store.head_object(key)
            from maps.storage.store import if_none_match_matches

            if if_none_match_matches(if_none_match, meta.etag):
                raise NotModifiedError(f"Object {key!r} not modified", etag=meta.etag)
            start, end = _parse_single_http_range(range_header, meta.size)
            stream = store.open_range(key, start, end, if_none_match=if_none_match)
            is_range = True
        else:
            stream = store.open_full(key, if_none_match=if_none_match)
            is_range = False

        with stream:
            self.send_response(stream.status)
            self.send_header("Content-Type", stream.metadata.content_type)
            self.send_header("Content-Length", str(stream.content_length))
            self.send_header("ETag", stream.metadata.etag)
            self.send_header("Accept-Ranges", "bytes")
            if stream.content_range:
                self.send_header("Content-Range", stream.content_range)
            if stream.metadata.last_modified:
                self.send_header("Last-Modified", stream.metadata.last_modified)
            for mk, mv in stream.metadata.metadata.items():
                self.send_header(f"x-amz-meta-{mk}", mv)
            self.send_header("Connection", "close")
            self.end_headers()
            sent = 0
            try:
                for chunk in stream:
                    self.wfile.write(chunk)
                    sent += len(chunk)
            except (BrokenPipeError, ConnectionResetError):
                pass
            owner.metrics.record_downloaded(sent, is_range=is_range)
        self.close_connection = True

    def _do_put(
        self,
        store: FilesystemObjectStore,
        key: str,
        req_headers: Mapping[str, str],
        body: bytes,
        owner: LocalS3V4Server,
    ) -> None:
        content_type = req_headers.get("content-type", "application/octet-stream")
        if_match = req_headers.get("if-match")
        if_none_match = req_headers.get("if-none-match")
        custom_meta = {
            k[11:]: v for k, v in req_headers.items() if k.startswith("x-amz-meta-")
        }
        meta = store.put_object(
            key,
            body,
            content_type=content_type,
            metadata=custom_meta,
            if_match=if_match,
            if_none_match=if_none_match,
        )
        owner.metrics.record_uploaded(len(body))
        self.send_response(200)
        self.send_header("ETag", meta.etag)
        self.send_header("Content-Length", "0")
        self.send_header("Connection", "close")
        self.end_headers()
        self.close_connection = True

    def do_GET(self) -> None:
        self._handle_any()

    def do_HEAD(self) -> None:
        self._handle_any()

    def do_PUT(self) -> None:
        self._handle_any()

    def do_DELETE(self) -> None:
        self._handle_any()

    def do_POST(self) -> None:
        self._handle_any()


class LocalS3V4Server:
    """Thread-safe local S3v4 HTTP server enforcing SigV4 auth and per-bucket ACLs."""

    def __init__(
        self,
        root_dir: Path | str,
        *,
        host: str = "127.0.0.1",
        port: int = 0,
        region: str = "auto",
        max_clock_skew_seconds: int = 900,
        virtual_host_domains: Iterable[str] = ("s3.localtest.invalid", "t3.storageapi.dev"),
    ) -> None:
        self._root_dir = Path(root_dir).resolve()
        self._root_dir.mkdir(parents=True, exist_ok=True)
        self._host = host
        self._requested_port = port
        self._region = region
        self._max_clock_skew_seconds = max_clock_skew_seconds
        self._virtual_host_domains = tuple(d.lower().lstrip(".") for d in virtual_host_domains)
        self._buckets_lock = threading.RLock()
        self._buckets: dict[str, FilesystemObjectStore] = {}
        self._registry = CredentialRegistry()
        self._metrics = ServerMetrics()
        self._httpd: _S3ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None

    @property
    def host(self) -> str:
        return self._host

    @property
    def port(self) -> int:
        if self._httpd is None:
            return self._requested_port
        return int(self._httpd.server_address[1])

    @property
    def url(self) -> str:
        return f"http://{self._host}:{self.port}"

    @property
    def region(self) -> str:
        return self._region

    @property
    def max_clock_skew_seconds(self) -> int:
        return self._max_clock_skew_seconds

    @property
    def registry(self) -> CredentialRegistry:
        return self._registry

    @property
    def metrics(self) -> ServerMetrics:
        return self._metrics

    def add_bucket(
        self, bucket_name: str, *, zone: BucketZone = BucketZone.PUBLISHED
    ) -> FilesystemObjectStore:
        if not _BUCKET_NAME_RE.match(bucket_name):
            raise ValueError(f"Invalid S3 bucket name: {bucket_name!r}")
        with self._buckets_lock:
            store = FilesystemObjectStore(self._root_dir / bucket_name, zone=zone)
            self._buckets[bucket_name] = store
            return store

    def get_bucket_store(self, bucket_name: str) -> FilesystemObjectStore | None:
        with self._buckets_lock:
            return self._buckets.get(bucket_name)

    def add_principal(
        self,
        access_key_id: str,
        secret_access_key: str,
        permissions: Mapping[str, Iterable[str]],
    ) -> Principal:
        principal = Principal(
            access_key_id=access_key_id,
            secret_access_key=secret_access_key,
            permissions={b: frozenset(ops) for b, ops in permissions.items()},
        )
        return self._registry.add_principal(principal)

    def rotate_principal(
        self,
        old_access_key_id: str,
        new_access_key_id: str,
        new_secret_access_key: str,
    ) -> Principal:
        return self._registry.rotate_principal(
            old_access_key_id, new_access_key_id, new_secret_access_key
        )

    def resolve_bucket_and_key(self, host_header: str, raw_path: str) -> tuple[str, str]:
        """Resolve (bucket, key) from either virtual-hosted Host header or path-style URI."""
        stripped_host = host_header.strip().lower()
        if stripped_host.startswith("["):
            host_no_port = stripped_host.split("]", 1)[0].lstrip("[")
        else:
            host_no_port = stripped_host.split(":", 1)[0]
        for domain in self._virtual_host_domains:
            suffix = f".{domain}"
            if host_no_port.endswith(suffix):
                candidate_bucket = host_no_port[: -len(suffix)]
                if candidate_bucket and "." not in candidate_bucket:
                    key = unquote(raw_path.lstrip("/"))
                    return candidate_bucket, key

        with self._buckets_lock:
            known_buckets = tuple(self._buckets.keys())
        for bucket in known_buckets:
            if host_no_port.startswith(f"{bucket}."):
                key = unquote(raw_path.lstrip("/"))
                return bucket, key

        trimmed = raw_path.lstrip("/")
        if not trimmed:
            return "", ""
        parts = trimmed.split("/", 1)
        bucket = unquote(parts[0])
        key = unquote(parts[1]) if len(parts) > 1 else ""
        return bucket, key

    def start(self) -> LocalS3V4Server:
        if self._httpd is not None:
            return self
        self._httpd = _S3ThreadingHTTPServer(
            (self._host, self._requested_port), _S3RequestHandler, owner=self
        )
        self._thread = threading.Thread(
            target=self._httpd.serve_forever,
            kwargs={"poll_interval": 0.05},
            daemon=True,
            name="local-s3v4-server",
        )
        self._thread.start()
        return self

    def stop(self) -> None:
        if self._httpd is not None:
            self._httpd.shutdown()
            self._httpd.server_close()
            self._httpd = None
        if self._thread is not None:
            self._thread.join(timeout=5.0)
            self._thread = None

    def __enter__(self) -> LocalS3V4Server:
        return self.start()

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.stop()
