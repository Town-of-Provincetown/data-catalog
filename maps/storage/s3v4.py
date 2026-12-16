"""Pure-stdlib S3v4 HTTP/HTTPS object storage client."""

from __future__ import annotations

import http.client
import ipaddress
import re
import socket
import ssl
import time
import xml.etree.ElementTree as ET
from collections.abc import Iterator, Mapping, Sequence
from urllib.parse import quote, urlsplit

from maps.storage.errors import (
    NotModifiedError,
    ObjectNotFoundError,
    PreconditionFailedError,
    RangeNotSatisfiableError,
    StorageConfigurationError,
    StoragePermissionError,
    StorageRequestError,
    redact_secrets,
)
from maps.storage.policy import BucketConfig
from maps.storage.sigv4 import canonical_query_string, sha256_hex, sign_s3_request
from maps.storage.store import (
    ByteStream,
    ListObjectsResult,
    ObjectMetadata,
    ObjectResponse,
    normalize_strong_etag,
)

_CONTENT_RANGE_TOTAL_RE = re.compile(
    r"\Abytes\s+(?:[0-9]+-[0-9]+|\*)/([0-9]+)\Z",
    re.IGNORECASE | re.ASCII,
)
_META_KEY_RE = re.compile(r"\A[a-z0-9_-]{1,64}\Z", re.ASCII)
_TRANSIENT_TRANSPORT_ERRORS = (
    TimeoutError,
    socket.timeout,
    ConnectionResetError,
    ConnectionAbortedError,
    BrokenPipeError,
    http.client.RemoteDisconnected,
    http.client.BadStatusLine,
    ssl.SSLEOFError,
)
_RETRYABLE_STATUSES = frozenset({429, 500, 502, 503, 504})


def _encode_key_segments(key: str) -> str:
    if not key:
        return ""
    return "/".join(quote(seg, safe="-_.~") for seg in key.split("/"))


def _is_ip_or_localhost(host: str) -> bool:
    stripped = host.strip("[]").lower()
    if stripped in ("localhost", "localhost.localdomain"):
        return True
    try:
        ipaddress.ip_address(stripped)
        return True
    except ValueError:
        return False


def _strip_xml_ns(tag: str) -> str:
    if "}" in tag:
        return tag.rsplit("}", 1)[1]
    return tag


def _parse_s3_error_xml(body: bytes) -> tuple[str | None, str | None]:
    if not body:
        return None, None
    try:
        root = ET.fromstring(body)
    except ET.ParseError:
        return None, None
    code: str | None = None
    message: str | None = None
    for child in root:
        tag = _strip_xml_ns(child.tag)
        if tag == "Code" and child.text:
            code = child.text.strip()
        elif tag == "Message" and child.text:
            message = child.text.strip()
    return code, message


def _parse_total_from_content_range(header: str | None) -> int | None:
    if not header:
        return None
    match = _CONTENT_RANGE_TOTAL_RE.match(header.strip())
    if not match:
        return None
    return int(match.group(1))


class S3V4Client:
    """Zero-dependency S3v4 client supporting path-style, virtual-hosted-style, and streaming ranges."""

    def __init__(
        self,
        config: BucketConfig,
        *,
        timeout_seconds: float = 30.0,
        max_retries: int = 2,
        retry_backoff_seconds: float = 0.2,
    ) -> None:
        if timeout_seconds <= 0:
            raise StorageConfigurationError("timeout_seconds must be positive")
        if max_retries < 0:
            raise StorageConfigurationError("max_retries must be non-negative")
        if retry_backoff_seconds < 0:
            raise StorageConfigurationError("retry_backoff_seconds must be non-negative")
        self._config = config
        self._timeout = float(timeout_seconds)
        self._max_retries = int(max_retries)
        self._retry_backoff = float(retry_backoff_seconds)

        parsed = urlsplit(config.endpoint)
        if parsed.scheme not in ("http", "https") or not parsed.hostname:
            raise StorageConfigurationError(
                f"Invalid S3 endpoint URL for zone {config.zone.value!r}"
            )
        self._scheme = parsed.scheme
        self._endpoint_host = parsed.hostname
        self._default_port = 443 if self._scheme == "https" else 80
        self._port = parsed.port or self._default_port
        self._signing_region = config.region.strip() or "us-east-1"

        if config.addressing_style == "auto":
            self._addressing_style = (
                "path" if _is_ip_or_localhost(self._endpoint_host) else "virtual"
            )
        else:
            self._addressing_style = config.addressing_style

        if self._addressing_style == "virtual":
            self._logical_host = f"{config.bucket}.{self._endpoint_host}"
        else:
            self._logical_host = self._endpoint_host

        formatted_host = (
            f"[{self._logical_host}]"
            if ":" in self._logical_host and not self._logical_host.startswith("[")
            else self._logical_host
        )
        if self._port == self._default_port:
            self._host_header = formatted_host
        else:
            self._host_header = f"{formatted_host}:{self._port}"

        self._connect_host = (
            config.connect_host.strip() if config.connect_host else self._logical_host
        )
        self._ssl_context = (
            ssl.create_default_context() if self._scheme == "https" else None
        )

    @property
    def config(self) -> BucketConfig:
        return self._config

    @property
    def addressing_style(self) -> str:
        return self._addressing_style

    @property
    def host_header(self) -> str:
        return self._host_header

    def __repr__(self) -> str:
        return f"S3V4Client(config={self._config!r}, addressing_style={self._addressing_style!r})"

    def _request_path(self, key: str) -> str:
        encoded_key = _encode_key_segments(key)
        if self._addressing_style == "virtual":
            return f"/{encoded_key}" if encoded_key else "/"
        encoded_bucket = quote(self._config.bucket, safe="-_.~")
        if encoded_key:
            return f"/{encoded_bucket}/{encoded_key}"
        return f"/{encoded_bucket}"

    def _open_connection(self) -> http.client.HTTPConnection:
        if self._scheme == "https":
            return http.client.HTTPSConnection(
                self._connect_host,
                self._port,
                timeout=self._timeout,
                context=self._ssl_context,
            )
        return http.client.HTTPConnection(
            self._connect_host,
            self._port,
            timeout=self._timeout,
        )

    def _headers_to_lower_dict(
        self, response: http.client.HTTPResponse
    ) -> dict[str, str]:
        return {k.lower(): v for k, v in response.getheaders()}

    def _parse_metadata(
        self,
        key: str,
        headers: Mapping[str, str],
        *,
        fallback_size: int = 0,
    ) -> ObjectMetadata:
        custom_meta: dict[str, str] = {}
        for k, v in headers.items():
            lk = k.lower()
            if lk.startswith("x-amz-meta-"):
                custom_meta[lk[11:]] = v
        total_from_range = _parse_total_from_content_range(headers.get("content-range"))
        if total_from_range is not None:
            size = total_from_range
        else:
            raw_len = headers.get("content-length")
            clean_len = raw_len.strip() if raw_len is not None else ""
            size = (
                int(clean_len)
                if clean_len.isascii() and clean_len.isdigit()
                else fallback_size
            )
        return ObjectMetadata(
            key=key,
            size=size,
            etag=normalize_strong_etag(headers.get("etag")),
            content_type=headers.get("content-type", "application/octet-stream"),
            last_modified=headers.get("last-modified", ""),
            metadata=custom_meta,
        )

    def _raise_for_status(
        self,
        status: int,
        headers: Mapping[str, str],
        body: bytes,
        *,
        method: str,
        key: str,
    ) -> None:
        secrets = (self._config.access_key_id, self._config.secret_access_key)
        if status == 304:
            raise NotModifiedError(
                f"Object {key!r} not modified",
                etag=normalize_strong_etag(headers.get("etag")),
                extra_secrets=secrets,
            )
        code, xml_msg = _parse_s3_error_xml(body)
        detail = xml_msg or (body.decode("utf-8", errors="replace").strip()[:200] if body else "")
        msg = f"S3 {method} {key!r} failed with HTTP {status}"
        if code:
            msg += f" ({code})"
        if detail:
            msg += f": {detail}"

        if status == 403:
            raise StoragePermissionError(
                msg, code=code or "AccessDenied", status=403, extra_secrets=secrets
            )
        if status == 404:
            raise ObjectNotFoundError(
                msg, code=code or "NoSuchKey", status=404, extra_secrets=secrets
            )
        if status == 412:
            raise PreconditionFailedError(
                msg, code=code or "PreconditionFailed", status=412, extra_secrets=secrets
            )
        if status == 416:
            total_size = _parse_total_from_content_range(headers.get("content-range"))
            raise RangeNotSatisfiableError(
                msg,
                total_size=total_size,
                code=code or "InvalidRange",
                status=416,
                extra_secrets=secrets,
            )
        raise StorageRequestError(
            msg, code=code, status=status, extra_secrets=secrets
        )

    def _send(
        self,
        method: str,
        key: str,
        *,
        query_params: Sequence[tuple[str, str]] | None = None,
        extra_headers: Mapping[str, str] | None = None,
        body: bytes = b"",
    ) -> tuple[http.client.HTTPConnection, http.client.HTTPResponse]:
        upper_method = method.upper()
        path = self._request_path(key)
        headers: dict[str, str] = {"host": self._host_header}
        if extra_headers:
            for k, v in extra_headers.items():
                headers[k.lower()] = str(v)

        qs = canonical_query_string(query_params)
        target = f"{path}?{qs}" if qs else path

        is_conditional_write = upper_method == "PUT" and (
            "if-match" in headers or "if-none-match" in headers
        )
        retry_after_send = upper_method in ("HEAD", "GET", "DELETE") or (
            upper_method == "PUT" and not is_conditional_write
        )

        last_exc: Exception | None = None
        for attempt in range(self._max_retries + 1):
            signed = sign_s3_request(
                upper_method,
                path,
                query_params,
                headers,
                body,
                access_key_id=self._config.access_key_id,
                secret_access_key=self._config.secret_access_key,
                region=self._signing_region,
            )

            conn = self._open_connection()
            sent = False
            try:
                conn.connect()
                conn.putrequest(
                    upper_method, target, skip_host=True, skip_accept_encoding=True
                )
                for name, value in signed.items():
                    conn.putheader(name, value)
                conn.putheader("connection", "close")
                if upper_method in ("PUT", "POST") or body:
                    conn.putheader("content-length", str(len(body)))
                sent = True
                conn.endheaders(body if body else None)
                resp = conn.getresponse()
                if (
                    resp.status in _RETRYABLE_STATUSES
                    and retry_after_send
                    and attempt < self._max_retries
                ):
                    try:
                        resp.close()
                    finally:
                        conn.close()
                    if self._retry_backoff > 0:
                        time.sleep(self._retry_backoff * (2**attempt))
                    continue
                return conn, resp
            except _TRANSIENT_TRANSPORT_ERRORS as exc:
                conn.close()
                last_exc = exc
                can_retry = (not sent or retry_after_send) and attempt < self._max_retries
                if can_retry:
                    if self._retry_backoff > 0:
                        time.sleep(self._retry_backoff * (2**attempt))
                    continue
                safe = redact_secrets(
                    f"S3 transport error during {upper_method} {key!r}: {exc}",
                    extra_secrets=(
                        self._config.access_key_id,
                        self._config.secret_access_key,
                    ),
                )
                raise StorageRequestError(safe) from exc
            except Exception as exc:
                conn.close()
                safe = redact_secrets(
                    f"S3 transport error during {upper_method} {key!r}: {exc}",
                    extra_secrets=(
                        self._config.access_key_id,
                        self._config.secret_access_key,
                    ),
                )
                raise StorageRequestError(safe) from exc

        safe = redact_secrets(
            f"S3 transport error during {upper_method} {key!r}: {last_exc}",
            extra_secrets=(self._config.access_key_id, self._config.secret_access_key),
        )
        raise StorageRequestError(safe) from last_exc

    def head_object(self, key: str) -> ObjectMetadata:
        conn, resp = self._send("HEAD", key)
        try:
            headers = self._headers_to_lower_dict(resp)
            resp.read()
            if resp.status != 200:
                self._raise_for_status(resp.status, headers, b"", method="HEAD", key=key)
            return self._parse_metadata(key, headers)
        finally:
            resp.close()
            conn.close()

    def get_object(
        self,
        key: str,
        *,
        byte_range: tuple[int, int] | None = None,
        if_none_match: str | None = None,
    ) -> ObjectResponse:
        if byte_range is not None:
            start, end = byte_range
            if start < 0 or end < start:
                raise ValueError(f"Invalid byte_range: {byte_range!r}")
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

    def _open_stream(
        self,
        key: str,
        *,
        byte_range: tuple[int, int] | None = None,
        chunk_size: int = 65536,
        if_none_match: str | None = None,
    ) -> ByteStream:
        if chunk_size <= 0:
            raise ValueError(f"chunk_size must be positive: {chunk_size!r}")
        extra: dict[str, str] = {}
        if byte_range is not None:
            start, end = byte_range
            if start < 0 or end < start:
                raise ValueError(f"Invalid byte range ({start}, {end})")
            extra["range"] = f"bytes={start}-{end}"
        if if_none_match is not None:
            extra["if-none-match"] = if_none_match

        conn, resp = self._send("GET", key, extra_headers=extra)
        try:
            headers = self._headers_to_lower_dict(resp)
            if resp.status not in (200, 206):
                err_body = resp.read()
                self._raise_for_status(resp.status, headers, err_body, method="GET", key=key)

            metadata = self._parse_metadata(key, headers)
            raw_cl = headers.get("content-length")
            clean_cl = raw_cl.strip() if raw_cl is not None else ""
            content_length = (
                int(clean_cl)
                if clean_cl.isascii() and clean_cl.isdigit()
                else metadata.size
            )
            content_range = headers.get("content-range")
            total_size = _parse_total_from_content_range(content_range)
            if total_size is None:
                total_size = metadata.size

            def _close() -> None:
                try:
                    resp.close()
                finally:
                    conn.close()

            def _chunk_iter() -> Iterator[bytes]:
                while True:
                    chunk = resp.read(chunk_size)
                    if not chunk:
                        break
                    yield chunk

            return ByteStream(
                metadata=metadata,
                status=resp.status,
                content_length=content_length,
                chunks=_chunk_iter(),
                close_callback=_close,
                content_range=content_range,
                total_size=total_size,
            )
        except Exception:
            try:
                resp.close()
            finally:
                conn.close()
            raise

    def open_range(
        self,
        key: str,
        start: int,
        end: int,
        *,
        chunk_size: int = 65536,
        if_none_match: str | None = None,
    ) -> ByteStream:
        return self._open_stream(
            key,
            byte_range=(start, end),
            chunk_size=chunk_size,
            if_none_match=if_none_match,
        )

    def open_full(
        self,
        key: str,
        *,
        chunk_size: int = 65536,
        if_none_match: str | None = None,
    ) -> ByteStream:
        return self._open_stream(
            key,
            byte_range=None,
            chunk_size=chunk_size,
            if_none_match=if_none_match,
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
                if not _META_KEY_RE.match(lk):
                    raise ValueError(f"Invalid S3 metadata header key: {k!r}")
                if lk == "sha256" and str(v).strip().lower() != digest:
                    raise ValueError(
                        f"Provided sha256 metadata {v!r} does not match payload digest {digest!r}"
                    )
                custom_meta[lk] = str(v)
        custom_meta["sha256"] = digest

        extra: dict[str, str] = {"content-type": content_type}
        for k, v in custom_meta.items():
            extra[f"x-amz-meta-{k}"] = v
        if if_match is not None:
            extra["if-match"] = if_match
        if if_none_match is not None:
            extra["if-none-match"] = if_none_match

        conn, resp = self._send("PUT", key, extra_headers=extra, body=data)
        try:
            headers = self._headers_to_lower_dict(resp)
            resp_body = resp.read()
            if resp.status not in (200, 201, 204):
                self._raise_for_status(resp.status, headers, resp_body, method="PUT", key=key)
            etag = normalize_strong_etag(headers.get("etag") or digest)
            return ObjectMetadata(
                key=key,
                size=len(data),
                etag=etag,
                content_type=content_type,
                last_modified=headers.get("last-modified", ""),
                metadata=custom_meta,
            )
        finally:
            resp.close()
            conn.close()

    def delete_object(self, key: str) -> None:
        conn, resp = self._send("DELETE", key)
        try:
            headers = self._headers_to_lower_dict(resp)
            resp_body = resp.read()
            if resp.status not in (200, 204):
                self._raise_for_status(
                    resp.status, headers, resp_body, method="DELETE", key=key
                )
        finally:
            resp.close()
            conn.close()

    def list_objects(
        self,
        prefix: str = "",
        *,
        max_keys: int = 1000,
        continuation_token: str | None = None,
    ) -> ListObjectsResult:
        if max_keys <= 0:
            raise ValueError(f"max_keys must be positive: {max_keys!r}")
        params: list[tuple[str, str]] = [
            ("list-type", "2"),
            ("max-keys", str(max_keys)),
        ]
        if prefix:
            params.append(("prefix", prefix))
        if continuation_token:
            params.append(("continuation-token", continuation_token))

        conn, resp = self._send("GET", "", query_params=params)
        try:
            headers = self._headers_to_lower_dict(resp)
            body = resp.read()
            if resp.status != 200:
                self._raise_for_status(resp.status, headers, body, method="GET", key=prefix)
        finally:
            resp.close()
            conn.close()

        try:
            root = ET.fromstring(body)
        except ET.ParseError as exc:
            raise StorageRequestError(f"Invalid S3 ListObjectsV2 XML response: {exc}") from exc

        is_truncated = False
        next_token: str | None = None
        items: list[ObjectMetadata] = []
        for child in root:
            tag = _strip_xml_ns(child.tag)
            if tag == "IsTruncated" and child.text:
                is_truncated = child.text.strip().lower() == "true"
            elif tag == "NextContinuationToken" and child.text:
                next_token = child.text.strip()
            elif tag == "Contents":
                entry: dict[str, str] = {}
                for sub in child:
                    entry[_strip_xml_ns(sub.tag)] = (sub.text or "").strip()
                key_name = entry.get("Key", "")
                if key_name:
                    raw_size = entry.get("Size", "0").strip()
                    if not (raw_size.isascii() and raw_size.isdigit()):
                        raise StorageRequestError(
                            f"Invalid object Size {raw_size!r} in ListObjectsV2 XML"
                        )
                    items.append(
                        ObjectMetadata(
                            key=key_name,
                            size=int(raw_size),
                            etag=normalize_strong_etag(entry.get("ETag", "")),
                            content_type="application/octet-stream",
                            last_modified=entry.get("LastModified", ""),
                        )
                    )
        return ListObjectsResult(
            keys=tuple(items),
            is_truncated=is_truncated,
            next_continuation_token=next_token,
        )
