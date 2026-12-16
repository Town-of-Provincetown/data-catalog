"""Typed storage exceptions and secret redaction for V5 map object storage."""

from __future__ import annotations

import re
from collections.abc import Iterable

_AUTH_HEADER_RE = re.compile(
    r"""(?i)\bauthorization["']?\s*[:=]\s*["']?(?:AWS4-HMAC-SHA256\b[^\r\n]*|(?:Bearer|Basic)\s+[^\s,"'<>}\]]+)""",
    re.ASCII,
)
_SIGV4_INLINE_RE = re.compile(
    r"AWS4-HMAC-SHA256\s+Credential=[^\r\n]+?(?=[\r\n\"']|\Z)"
)
_SIG_PARAM_RE = re.compile(
    r"""(?i)\b((?:X-Amz-)?(?:Signature|Credential|Security-Token))(["']?\s*[=:]\s*)(?:"[^"\r\n]*"|'[^'\r\n]*'|[^\s,&"'<>}\]]+)""",
    re.ASCII,
)
_SECRET_ASSIGN_RE = re.compile(
    r"""(?i)\b([A-Z0-9_]*(?:SECRET_ACCESS_KEY|ACCESS_KEY_ID|SECRET|PASSWORD|TOKEN|API_KEY))(["']?\s*[=:]\s*)(?:"[^"\r\n]*"|'[^'\r\n]*'|[^\s,&"'<>}\]]+)""",
    re.ASCII,
)
_KEY_PREFIX_RE = re.compile(
    r"(?<!\w)(?:"
    r"(?:AKIA|ASIA)[0-9A-Z]{16}(?!\w)"
    r"|(?:github_pat_|gh[pousr]_)[A-Za-z0-9_]{16,}(?!\w)"
    r"|sk-[A-Za-z0-9_-]{12,}(?!\w)"
    r"|(?:tid|tsec)_[A-Za-z0-9_+/=-]{16,}(?![A-Za-z0-9_+/=-])"
    r")",
    re.ASCII,
)
_URL_USERINFO_RE = re.compile(r"(?i)\b(https?://)[^/\s?#\"'<>]+@")
_LOCAL_PATH_RE = re.compile(r"(?:/(?:home|Users|Volumes)/[^\s\"'`<>]+)")


def redact_secrets(text: str, *, extra_secrets: Iterable[str] = ()) -> str:
    """Scrub AWS/Railway Tigris credentials, auth headers, URL userinfo, and local user paths."""
    if not text:
        return ""
    scrubbed = str(text)
    for secret in extra_secrets:
        if secret and len(secret) >= 4:
            scrubbed = scrubbed.replace(secret, "[REDACTED]")
    scrubbed = _URL_USERINFO_RE.sub(r"\1<redacted>@", scrubbed)
    scrubbed = _AUTH_HEADER_RE.sub("Authorization: [REDACTED]", scrubbed)
    scrubbed = _SIGV4_INLINE_RE.sub("AWS4-HMAC-SHA256 [REDACTED]", scrubbed)
    scrubbed = _SIG_PARAM_RE.sub(r"\1\2[REDACTED]", scrubbed)
    scrubbed = _SECRET_ASSIGN_RE.sub(r"\1\2[REDACTED]", scrubbed)
    scrubbed = _KEY_PREFIX_RE.sub("[REDACTED]", scrubbed)
    scrubbed = _LOCAL_PATH_RE.sub("<redacted-path>", scrubbed)
    return scrubbed


class StorageError(Exception):
    """Base exception for V5 map storage errors with automatic secret redaction."""

    def __init__(
        self,
        message: str,
        *,
        code: str | None = None,
        status: int | None = None,
        extra_secrets: Iterable[str] = (),
    ) -> None:
        self.code = code
        self.status = status
        safe_message = redact_secrets(message, extra_secrets=extra_secrets)
        super().__init__(safe_message)


class StorageConfigurationError(StorageError):
    """Raised when storage topology or environment configuration is invalid or unsafe."""


class StoragePermissionError(StorageError):
    """Raised when a role, credential, or request lacks permission (HTTP 403)."""


class ObjectNotFoundError(StorageError):
    """Raised when a requested bucket or object does not exist (HTTP 404)."""


class PreconditionFailedError(StorageError):
    """Raised on failed If-Match / If-None-Match conditional writes (HTTP 412)."""


class RangeNotSatisfiableError(StorageError):
    """Raised when an HTTP byte range cannot be satisfied (HTTP 416)."""

    def __init__(
        self,
        message: str,
        *,
        total_size: int | None = None,
        code: str | None = "InvalidRange",
        status: int | None = 416,
        extra_secrets: Iterable[str] = (),
    ) -> None:
        self.total_size = total_size
        super().__init__(message, code=code, status=status, extra_secrets=extra_secrets)


class NotModifiedError(StorageError):
    """Raised when If-None-Match matches the current object ETag (HTTP 304)."""

    def __init__(
        self,
        message: str = "Not Modified",
        *,
        etag: str | None = None,
        code: str | None = "NotModified",
        status: int | None = 304,
        extra_secrets: Iterable[str] = (),
    ) -> None:
        self.etag = etag
        super().__init__(message, code=code, status=status, extra_secrets=extra_secrets)


class StorageRequestError(StorageError):
    """Raised for unexpected HTTP transport, protocol, or server errors."""
