"""Strict RFC 9110 single-range, ETag, and conditional request helpers."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, timezone
from email.utils import format_datetime, parsedate_to_datetime

_MAX_BYTE_RANGE_DIGITS = 20
_SINGLE_BYTE_RANGE_RE = re.compile(
    rf"\Abytes=([0-9]{{0,{_MAX_BYTE_RANGE_DIGITS}}})-([0-9]{{0,{_MAX_BYTE_RANGE_DIGITS}}})\Z",
    re.IGNORECASE | re.ASCII,
)


class InvalidRangeError(ValueError):
    """Raised when an HTTP Range header is malformed, multi-range, or unsatisfiable."""

    def __init__(self, message: str, total: int) -> None:
        self.total = max(0, int(total))
        super().__init__(message)


@dataclass(frozen=True)
class ByteRange:
    """Resolved inclusive single byte range within a resource of known total size."""

    start: int
    end: int
    total: int

    def __post_init__(self) -> None:
        if (
            isinstance(self.start, bool)
            or isinstance(self.end, bool)
            or isinstance(self.total, bool)
        ):
            raise ValueError("ByteRange bounds must be integers")
        if self.total <= 0 or self.start < 0 or self.end < self.start or self.end >= self.total:
            raise ValueError(
                f"Invalid ByteRange(start={self.start}, end={self.end}, total={self.total})"
            )

    @property
    def length(self) -> int:
        return self.end - self.start + 1

    @property
    def content_range(self) -> str:
        return f"bytes {self.start}-{self.end}/{self.total}"


def parse_single_byte_range(range_header: str, size: int) -> ByteRange:
    """Parse an RFC 9110 single byte range against an object of exact byte length ``size``.

    Rejects multi-range headers, non-ASCII digits, unknown range units, zero-byte
    resources, reversed/out-of-bounds ranges, and zero-length suffix ranges.
    Clamps closed range endpoints >= ``size`` to ``size - 1`` per RFC 9110 §14.1.2
    (required by ``pmtiles.js`` initial 16 KiB probes on smaller archives).
    """
    if isinstance(size, bool) or not isinstance(size, int):
        raise InvalidRangeError("Resource size must be an integer", total=0)
    safe_size = max(0, size)
    if not isinstance(range_header, str):
        raise InvalidRangeError("Range header must be a string", total=safe_size)

    trimmed = range_header.strip()
    if not trimmed or "," in trimmed:
        raise InvalidRangeError(
            "Empty or multi-range Range header is not supported",
            total=safe_size,
        )

    match = _SINGLE_BYTE_RANGE_RE.fullmatch(trimmed)
    if not match:
        preview = trimmed if len(trimmed) <= 128 else f"{trimmed[:128]}..."
        raise InvalidRangeError(
            f"Malformed or unsupported Range header: {preview!r}",
            total=safe_size,
        )

    start_str, end_str = match.group(1), match.group(2)
    if not start_str and not end_str:
        raise InvalidRangeError("Empty byte range specifier", total=safe_size)
    if size <= 0:
        raise InvalidRangeError(
            "Cannot satisfy byte range on zero-byte resource",
            total=0,
        )

    if not start_str:
        try:
            suffix = int(end_str)
        except ValueError as exc:
            raise InvalidRangeError("Invalid suffix byte range length", total=size) from exc
        if suffix <= 0:
            raise InvalidRangeError("Zero-length suffix range is unsatisfiable", total=size)
        start = max(0, size - suffix)
        return ByteRange(start=start, end=size - 1, total=size)

    try:
        start = int(start_str)
    except ValueError as exc:
        raise InvalidRangeError("Invalid byte range start offset", total=size) from exc
    if start >= size:
        raise InvalidRangeError(
            f"Range start {start} >= resource size {size}",
            total=size,
        )

    if not end_str:
        return ByteRange(start=start, end=size - 1, total=size)

    try:
        end = int(end_str)
    except ValueError as exc:
        raise InvalidRangeError("Invalid byte range end offset", total=size) from exc
    if end < start:
        raise InvalidRangeError(
            f"Range end {end} < range start {start}",
            total=size,
        )
    return ByteRange(start=start, end=min(end, size - 1), total=size)


def normalize_strong_etag(etag: str) -> str:
    """Return a strong RFC 9110 quoted ETag (``"<opaque>"``), rejecting control chars and internal quotes.

    ``pmtiles.js`` ignores weak ETags (``W/...``), so delivery responses always emit
    strong quoted ETags.
    """
    if not isinstance(etag, str):
        raise ValueError("ETag must be a string")
    raw = etag.strip()
    if not raw:
        raise ValueError("ETag must be non-empty")
    if raw.startswith(("W/", "w/")):
        raw = raw[2:].strip()
    if raw.startswith('"') or raw.endswith('"'):
        if len(raw) < 2 or not (raw.startswith('"') and raw.endswith('"')):
            raise ValueError(f"Unbalanced quotes in ETag: {etag!r}")
        inner = raw[1:-1]
    else:
        inner = raw
    if not inner:
        raise ValueError("ETag opaque-tag must be non-empty")
    for ch in inner:
        code = ord(ch)
        if code < 0x20 or code == 0x7F or code > 0xFF or ch == '"':
            raise ValueError(f"Illegal character in ETag: {etag!r}")
    return f'"{inner}"'


def _parse_entity_tag(token: str) -> tuple[bool, str] | None:
    """Parse a single RFC 9110 entity-tag into ``(is_weak, quoted_opaque_tag)`` or None."""
    if not isinstance(token, str):
        return None
    raw = token.strip()
    if not raw:
        return None
    is_weak = False
    if raw.startswith("W/"):
        is_weak = True
        opaque = raw[2:]
    elif raw.startswith("w/"):
        # RFC 9110 §8.8.3: weak indicator is case-sensitive "W/" only.
        return None
    else:
        opaque = raw

    if len(opaque) < 2 or not (opaque.startswith('"') and opaque.endswith('"')):
        return None
    inner = opaque[1:-1]
    for ch in inner:
        code = ord(ch)
        if code < 0x20 or code == 0x7F or code > 0xFF or ch == '"':
            return None
    return is_weak, opaque


def _split_etag_list(header_value: str) -> list[str] | None:
    """Quote-aware comma splitter for RFC 9110 entity-tag lists. Returns None on unbalanced quotes."""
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
    if in_quotes:
        return None
    tail = "".join(current).strip()
    if tail:
        tokens.append(tail)
    return tokens


def matches_if_none_match(if_none_match: str | None, etag: str) -> bool:
    """Evaluate RFC 9110 §13.1.2 ``If-None-Match`` using weak comparison (§8.8.3.2).

    - Sole trimmed ``"*"`` matches any existing resource.
    - ``"*"`` inside a comma-separated list (e.g., ``'"wrong", *'``) is rejected and returns False.
    - Commas inside quoted tags (e.g., ``'"a,b", W/"c"'``) are preserved.
    - Unquoted or malformed tags are rejected.
    """
    if not if_none_match or not isinstance(if_none_match, str):
        return False
    trimmed = if_none_match.strip()
    if not trimmed:
        return False
    if trimmed == "*":
        return True

    target = _parse_entity_tag(etag)
    if target is None:
        return False
    target_opaque = target[1]

    tokens = _split_etag_list(trimmed)
    if tokens is None:
        return False
    # Per RFC 9110 §13.1.2 ABNF: If-None-Match = "*" / #entity-tag; "*" is illegal inside lists.
    if "*" in tokens:
        return False

    for token in tokens:
        parsed = _parse_entity_tag(token)
        if parsed is not None and parsed[1] == target_opaque:
            return True
    return False


def format_http_date(dt: datetime) -> str:
    """Format a timezone-aware datetime as an RFC 9110 IMF-fixdate (GMT)."""
    if not isinstance(dt, datetime) or dt.tzinfo is None:
        raise ValueError("HTTP-date formatting requires a timezone-aware datetime")
    return format_datetime(dt.astimezone(timezone.utc), usegmt=True)


def parse_http_date(value: datetime | str | None) -> datetime | None:
    """Parse an RFC 9110 HTTP-date string (or aware datetime) into whole-second UTC datetime."""
    if value is None:
        return None
    if isinstance(value, datetime):
        if value.tzinfo is None:
            return None
        return value.astimezone(timezone.utc).replace(microsecond=0)
    if not isinstance(value, str):
        return None
    trimmed = value.strip()
    if not trimmed:
        return None
    try:
        parsed = parsedate_to_datetime(trimmed)
    except (TypeError, ValueError, IndexError, OverflowError):
        return None
    if parsed is None or parsed.tzinfo is None:
        return None
    return parsed.astimezone(timezone.utc).replace(microsecond=0)


def if_range_allows_range(
    if_range: str | None,
    etag: str,
    last_modified: datetime | str | None,
) -> bool:
    """Evaluate RFC 9110 §13.1.5 ``If-Range``.

    Returns True when a ``Range`` request should be honored (206/416) and False when
    ``Range`` must be ignored so the server returns the full 200 representation.
    """
    if if_range is None:
        return True
    if not isinstance(if_range, str):
        return False
    trimmed = if_range.strip()
    if not trimmed:
        return False

    if trimmed.startswith(('"', "W/", "w/")):
        # Entity-tag comparison MUST use strong comparison only (RFC 9110 §13.1.5).
        if trimmed.startswith(("W/", "w/")):
            return False
        if not isinstance(etag, str):
            return False
        etag_trimmed = etag.strip()
        if etag_trimmed.startswith(("W/", "w/")):
            return False
        parsed_req = _parse_entity_tag(trimmed)
        parsed_cur = _parse_entity_tag(etag_trimmed)
        if parsed_req is None or parsed_cur is None:
            return False
        if parsed_req[0] or parsed_cur[0]:
            return False
        return parsed_req[1] == parsed_cur[1]

    req_dt = parse_http_date(trimmed)
    cur_dt = parse_http_date(last_modified)
    if req_dt is None or cur_dt is None:
        return False
    return req_dt == cur_dt
