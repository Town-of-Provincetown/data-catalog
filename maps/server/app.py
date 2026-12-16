"""Streaming read-only HTTP Range & CORS delivery application for published V5 map assets."""

from __future__ import annotations

import json
import logging
import threading
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from maps.server.config import DeliveryConfig
from maps.server.cors import ALLOW_METHODS, CorsPolicy
from maps.server.paths import (
    AssetRoute,
    ForbiddenRoute,
    HealthRoute,
    NotFoundRoute,
    resolve_route,
)
from maps.server.ranges import (
    InvalidRangeError,
    if_range_allows_range,
    matches_if_none_match,
    normalize_strong_etag,
    parse_single_byte_range,
)
from maps.storage.errors import (
    ObjectNotFoundError,
    RangeNotSatisfiableError,
    StorageConfigurationError,
    StorageError,
    StoragePermissionError,
    redact_secrets,
)
from maps.storage.keys import BucketZone
from maps.storage.policy import PrincipalRole
from maps.storage.store import ByteStream, ScopedObjectStore

SECURITY_HEADERS: tuple[tuple[str, str], ...] = (
    ("X-Content-Type-Options", "nosniff"),
    ("Referrer-Policy", "strict-origin"),
)


@dataclass
class StreamingResponse:
    """HTTP response supporting either a small in-memory body or a bounded-chunk ByteStream."""

    status: int
    headers: list[tuple[str, str]]
    body_bytes: bytes = b""
    stream: ByteStream | None = None

    def header_map(self) -> dict[str, str]:
        return {k.lower(): v for k, v in self.headers}

    def close(self) -> None:
        if self.stream is not None:
            self.stream.close()


class DeliveryMetrics:
    """Thread-safe request, byte-transfer, status, and client-disconnect telemetry counters."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._requests_total = 0
        self._wire_bytes_sent = 0
        self._status_counts: dict[int, int] = {}
        self._client_disconnects = 0

    def record_request(self, status: int) -> None:
        with self._lock:
            self._requests_total += 1
            self._status_counts[status] = self._status_counts.get(status, 0) + 1

    def record_wire_bytes(self, n: int) -> None:
        if n > 0:
            with self._lock:
                self._wire_bytes_sent += n

    def record_client_disconnect(self) -> None:
        with self._lock:
            self._client_disconnects += 1

    @property
    def requests_total(self) -> int:
        with self._lock:
            return self._requests_total

    @property
    def wire_bytes_sent(self) -> int:
        with self._lock:
            return self._wire_bytes_sent

    @property
    def status_counts(self) -> dict[int, int]:
        with self._lock:
            return dict(self._status_counts)

    @property
    def client_disconnects(self) -> int:
        with self._lock:
            return self._client_disconnects

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            return {
                "requests_total": self._requests_total,
                "wire_bytes_sent": self._wire_bytes_sent,
                "status_counts": dict(self._status_counts),
                "client_disconnects": self._client_disconnects,
            }


def _collect_headers(
    headers: Sequence[tuple[str, str]] | Mapping[str, str],
) -> dict[str, list[str]]:
    collected: dict[str, list[str]] = {}
    items = headers.items() if isinstance(headers, Mapping) else headers
    for name, value in items:
        key = str(name).strip().lower()
        collected.setdefault(key, []).append(str(value))
    return collected


def _join_header(multi: Mapping[str, list[str]], name: str) -> str | None:
    values = multi.get(name)
    if not values:
        return None
    return ", ".join(values)


def _single_origin(multi: Mapping[str, list[str]]) -> str | None:
    values = multi.get("origin")
    if not values or len(values) != 1:
        # Reject absent or duplicate Origin headers (smuggling defense).
        return None
    return values[0].strip()


class MapsDeliveryApp:
    """Read-only HTTP delivery core enforcing RFC 9110 Range/Conditional/CORS and least privilege."""

    def __init__(
        self,
        store: ScopedObjectStore,
        config: DeliveryConfig,
        *,
        logger: logging.Logger | None = None,
    ) -> None:
        if not isinstance(store, ScopedObjectStore):
            raise StorageConfigurationError(
                "MapsDeliveryApp requires a ScopedObjectStore bound to DELIVERY/PUBLISHED"
            )
        if store.role is not PrincipalRole.DELIVERY:
            raise StoragePermissionError(
                f"MapsDeliveryApp refuses non-DELIVERY store role: {store.role.value!r}",
                code="AccessDenied",
                status=403,
            )
        if store.zone is not BucketZone.PUBLISHED:
            raise StoragePermissionError(
                f"MapsDeliveryApp refuses non-PUBLISHED store zone: {store.zone.value!r}",
                code="AccessDenied",
                status=403,
            )

        self._store = store
        self._config = config
        self._cors = CorsPolicy(config.allowed_origins)
        self._metrics = DeliveryMetrics()
        self._logger = logger or logging.getLogger("maps.delivery")

    @property
    def store(self) -> ScopedObjectStore:
        return self._store

    @property
    def config(self) -> DeliveryConfig:
        return self._config

    @property
    def cors(self) -> CorsPolicy:
        return self._cors

    @property
    def metrics(self) -> DeliveryMetrics:
        return self._metrics

    @property
    def logger(self) -> logging.Logger:
        return self._logger

    def log_event(self, level: int, event: str, **fields: Any) -> None:
        """Emit a single-line secret-redacted JSON log event compatible with Railway log ingestion."""
        payload: dict[str, Any] = {
            "event": event,
            "level": logging.getLevelName(level).lower(),
        }
        for key, val in fields.items():
            payload[key] = redact_secrets(val) if isinstance(val, str) else val
        if "method" in payload and "path" in payload and "status" in payload:
            summary = f"{event}: {payload['method']} {payload['path']} -> {payload['status']}"
        else:
            summary = event
        payload["message"] = redact_secrets(summary)
        self._logger.log(level, json.dumps(payload, sort_keys=True, separators=(",", ":")))

    def _json_response(
        self,
        status: int,
        payload: dict[str, Any],
        *,
        method: str,
        origin: str | None,
        forbidden: bool = False,
        extra_headers: Sequence[tuple[str, str]] = (),
    ) -> StreamingResponse:
        body = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
        headers: list[tuple[str, str]] = [
            ("Content-Type", "application/json; charset=utf-8"),
            ("Content-Length", str(len(body))),
            ("Cache-Control", "no-store"),
        ]
        headers.extend(extra_headers)
        headers.extend(SECURITY_HEADERS)
        headers.extend(self._cors.response_headers(origin, forbidden=forbidden))
        return StreamingResponse(
            status=status,
            headers=headers,
            body_bytes=b"" if method == "HEAD" else body,
        )

    def handle_request(
        self,
        method: str,
        raw_target: str,
        headers: Sequence[tuple[str, str]] | Mapping[str, str] = (),
    ) -> StreamingResponse:
        """Route and process a single HTTP request, returning a StreamingResponse."""
        req_method = method if isinstance(method, str) else str(method)
        multi = _collect_headers(headers)
        origin = _single_origin(multi)

        # 1. Method allowlist (strictly read-only, case-sensitive per RFC 9110 §9.1: GET, HEAD, OPTIONS).
        if req_method not in ("GET", "HEAD", "OPTIONS"):
            return self._json_response(
                405,
                {"error": "method_not_allowed"},
                method=req_method,
                origin=origin,
                forbidden=True,
                extra_headers=(("Allow", ALLOW_METHODS),),
            )

        # 2. Raw-target security validation and canonical route resolution.
        route = resolve_route(
            raw_target,
            immutable_max_age=self._config.immutable_max_age,
            current_manifest_max_age=self._config.current_manifest_max_age,
        )

        if isinstance(route, ForbiddenRoute):
            return self._json_response(
                403,
                {"error": "forbidden"},
                method=req_method,
                origin=origin,
                forbidden=True,
            )

        if isinstance(route, NotFoundRoute):
            return self._json_response(
                404,
                {"error": "not_found"},
                method=req_method,
                origin=origin,
            )

        if isinstance(route, HealthRoute):
            if req_method == "OPTIONS":
                resp_headers: list[tuple[str, str]] = [
                    ("Allow", ALLOW_METHODS),
                    ("Content-Length", "0"),
                    ("Cache-Control", "no-store"),
                ]
                resp_headers.extend(SECURITY_HEADERS)
                resp_headers.extend(
                    self._cors.response_headers(origin, is_preflight=True)
                )
                return StreamingResponse(status=204, headers=resp_headers)
            return self._json_response(
                200,
                {"service": "maps-delivery", "status": "ok"},
                method=req_method,
                origin=origin,
            )

        assert isinstance(route, AssetRoute)

        # 3. CORS preflight for valid asset/manifest routes.
        if req_method == "OPTIONS":
            preflight_headers: list[tuple[str, str]] = [
                ("Allow", ALLOW_METHODS),
                ("Content-Length", "0"),
                ("Cache-Control", "no-store"),
            ]
            preflight_headers.extend(SECURITY_HEADERS)
            preflight_headers.extend(
                self._cors.response_headers(origin, is_preflight=True)
            )
            return StreamingResponse(status=204, headers=preflight_headers)

        # 4. Fetch object metadata via HEAD (reads 0 payload bytes).
        try:
            meta = self._store.head_object(route.key)
        except ObjectNotFoundError:
            return self._json_response(
                404,
                {"error": "not_found"},
                method=req_method,
                origin=origin,
            )
        except StoragePermissionError as exc:
            self.log_event(
                logging.WARNING,
                "storage_permission_denied",
                key=route.key,
                detail=str(exc),
            )
            return self._json_response(
                403,
                {"error": "forbidden"},
                method=req_method,
                origin=origin,
                forbidden=True,
            )
        except StorageError as exc:
            self.log_event(
                logging.ERROR,
                "storage_head_error",
                key=route.key,
                detail=str(exc),
            )
            return self._json_response(
                502,
                {"error": "upstream_error"},
                method=req_method,
                origin=origin,
            )

        try:
            etag = normalize_strong_etag(meta.etag)
        except ValueError as exc:
            self.log_event(
                logging.ERROR,
                "invalid_upstream_etag",
                key=route.key,
                detail=str(exc),
            )
            return self._json_response(
                502,
                {"error": "upstream_error"},
                method=req_method,
                origin=origin,
            )

        common_headers: list[tuple[str, str]] = [
            ("Accept-Ranges", "bytes"),
            ("ETag", etag),
            ("Cache-Control", route.cache_control),
        ]
        if meta.last_modified:
            common_headers.append(("Last-Modified", meta.last_modified))
        common_headers.extend(SECURITY_HEADERS)
        common_headers.extend(self._cors.response_headers(origin))

        # 5. RFC 9110 §13.1.2 If-None-Match (evaluated BEFORE Range on both GET and HEAD).
        if_none_match = _join_header(multi, "if-none-match")
        if matches_if_none_match(if_none_match, etag):
            return StreamingResponse(status=304, headers=common_headers, body_bytes=b"")

        # 6. RFC 9110 §5.3 + §13.1.5 combine duplicate Range headers & evaluate If-Range.
        range_header = _join_header(multi, "range")
        if_range = _join_header(multi, "if-range")
        if range_header is not None and if_range is not None:
            if not if_range_allows_range(if_range, etag, meta.last_modified):
                range_header = None

        # 7. RFC 9110 §14.1.2 Range evaluation (identical on GET and HEAD).
        if range_header is not None:
            try:
                byte_range = parse_single_byte_range(range_header, meta.size)
            except InvalidRangeError:
                err_headers: list[tuple[str, str]] = [
                    ("Content-Range", f"bytes */{meta.size}"),
                    ("Content-Length", "0"),
                    ("Accept-Ranges", "bytes"),
                    ("ETag", etag),
                    ("Cache-Control", "no-store"),
                ]
                if meta.last_modified:
                    err_headers.append(("Last-Modified", meta.last_modified))
                err_headers.extend(SECURITY_HEADERS)
                err_headers.extend(self._cors.response_headers(origin))
                return StreamingResponse(status=416, headers=err_headers, body_bytes=b"")

            partial_headers: list[tuple[str, str]] = [
                ("Content-Type", route.content_type),
                ("Content-Range", byte_range.content_range),
                ("Content-Length", str(byte_range.length)),
            ]
            partial_headers.extend(common_headers)

            if req_method == "HEAD":
                return StreamingResponse(status=206, headers=partial_headers, body_bytes=b"")

            try:
                stream = self._store.open_range(
                    route.key,
                    byte_range.start,
                    byte_range.end,
                    chunk_size=self._config.chunk_size,
                )
            except ObjectNotFoundError:
                return self._json_response(
                    404,
                    {"error": "not_found"},
                    method=req_method,
                    origin=origin,
                )
            except StoragePermissionError as exc:
                self.log_event(
                    logging.WARNING,
                    "storage_permission_denied",
                    key=route.key,
                    detail=str(exc),
                )
                return self._json_response(
                    403,
                    {"error": "forbidden"},
                    method=req_method,
                    origin=origin,
                    forbidden=True,
                )
            except RangeNotSatisfiableError:
                err_headers = [
                    ("Content-Range", f"bytes */{meta.size}"),
                    ("Content-Length", "0"),
                    ("Accept-Ranges", "bytes"),
                    ("ETag", etag),
                    ("Cache-Control", "no-store"),
                ]
                if meta.last_modified:
                    err_headers.append(("Last-Modified", meta.last_modified))
                err_headers.extend(SECURITY_HEADERS)
                err_headers.extend(self._cors.response_headers(origin))
                return StreamingResponse(status=416, headers=err_headers, body_bytes=b"")
            except StorageError as exc:
                self.log_event(
                    logging.ERROR,
                    "storage_range_error",
                    key=route.key,
                    detail=str(exc),
                )
                return self._json_response(
                    502,
                    {"error": "upstream_error"},
                    method=req_method,
                    origin=origin,
                )

            stream_partial_headers: list[tuple[str, str]] = [
                ("Content-Type", route.content_type),
                ("Content-Range", stream.content_range or byte_range.content_range),
                ("Content-Length", str(stream.content_length)),
            ]
            stream_partial_headers.extend(common_headers)
            return StreamingResponse(status=206, headers=stream_partial_headers, stream=stream)

        # 8. Full representation (200 OK).
        full_headers: list[tuple[str, str]] = [
            ("Content-Type", route.content_type),
            ("Content-Length", str(meta.size)),
        ]
        full_headers.extend(common_headers)

        if req_method == "HEAD" or meta.size == 0:
            return StreamingResponse(status=200, headers=full_headers, body_bytes=b"")

        try:
            stream = self._store.open_full(
                route.key,
                chunk_size=self._config.chunk_size,
            )
        except ObjectNotFoundError:
            return self._json_response(
                404,
                {"error": "not_found"},
                method=req_method,
                origin=origin,
            )
        except StoragePermissionError as exc:
            self.log_event(
                logging.WARNING,
                "storage_permission_denied",
                key=route.key,
                detail=str(exc),
            )
            return self._json_response(
                403,
                {"error": "forbidden"},
                method=req_method,
                origin=origin,
                forbidden=True,
            )
        except StorageError as exc:
            self.log_event(
                logging.ERROR,
                "storage_full_error",
                key=route.key,
                detail=str(exc),
            )
            return self._json_response(
                502,
                {"error": "upstream_error"},
                method=req_method,
                origin=origin,
            )

        stream_full_headers: list[tuple[str, str]] = [
            ("Content-Type", route.content_type),
            ("Content-Length", str(stream.content_length)),
        ]
        stream_full_headers.extend(common_headers)
        return StreamingResponse(status=200, headers=stream_full_headers, stream=stream)
