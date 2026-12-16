"""Strict CORS origin validation and header builder for read-only map asset delivery."""

from __future__ import annotations

import re
from collections.abc import Iterable

_ORIGIN_RE = re.compile(
    r"\A(https?)://([A-Za-z0-9.-]+)(?::([0-9]{1,5}))?\Z",
    re.ASCII,
)
_PORT_WILDCARD_RULE_RE = re.compile(
    r"\A(https?)://([A-Za-z0-9.-]+):\*\Z",
    re.ASCII,
)

ALLOW_METHODS = "GET, HEAD, OPTIONS"
ALLOW_HEADERS = "Range, If-None-Match, If-Modified-Since"
EXPOSE_HEADERS = "Accept-Ranges, Content-Length, Content-Range, ETag"
PREFLIGHT_MAX_AGE = "86400"


def _normalize_host(host: str) -> str | None:
    lowered = host.lower()
    if not lowered or ".." in lowered:
        return None
    if lowered[0] in (".", "-") or lowered[-1] in (".", "-"):
        return None
    return lowered


def parse_origin(raw: str) -> tuple[str, str, int] | None:
    """Strictly parse an HTTP Origin header into ``(scheme, host, effective_port)``.

    Rejects ``null``, paths, trailing slashes, queries, fragments, userinfo,
    whitespace, control characters, malformed hosts, and ports outside 1..65535.
    """
    if not isinstance(raw, str) or not raw:
        return None
    match = _ORIGIN_RE.fullmatch(raw)
    if not match:
        return None
    scheme = match.group(1).lower()
    host = _normalize_host(match.group(2))
    if host is None:
        return None
    port_str = match.group(3)
    if port_str is None:
        port = 443 if scheme == "https" else 80
    else:
        if len(port_str) > 1 and port_str.startswith("0"):
            return None
        port = int(port_str)
        if not (1 <= port <= 65535):
            return None
    return scheme, host, port


class CorsPolicy:
    """Configurable read-only CORS policy supporting exact origins, ``<scheme>://<host>:*``, or ``*``.

    Never emits ``Access-Control-Allow-Credentials``.
    Always emits ``Vary: Origin`` in allowlist mode (even when the origin is absent or denied)
    so downstream CDNs never serve a cached cross-origin header to an unauthorized origin.
    """

    def __init__(self, allowed_origins: Iterable[str]) -> None:
        rules = tuple(str(item).strip() for item in allowed_origins)
        if not rules:
            raise ValueError("CORS allowed_origins must contain at least one rule")

        wildcard = False
        exact_rules: set[tuple[str, str, int]] = set()
        port_wildcard_rules: set[tuple[str, str]] = set()

        for rule in rules:
            if not rule:
                raise ValueError("CORS allowed_origins contains an empty rule")
            if rule == "*":
                wildcard = True
                continue
            pw_match = _PORT_WILDCARD_RULE_RE.fullmatch(rule)
            if pw_match:
                scheme = pw_match.group(1).lower()
                host = _normalize_host(pw_match.group(2))
                if host is None:
                    raise ValueError(f"Invalid host in CORS rule: {rule!r}")
                port_wildcard_rules.add((scheme, host))
                continue
            parsed = parse_origin(rule)
            if parsed is None:
                raise ValueError(f"Invalid CORS allowed origin rule: {rule!r}")
            exact_rules.add(parsed)

        if wildcard and (exact_rules or port_wildcard_rules):
            raise ValueError("CORS wildcard '*' cannot be mixed with explicit origin rules")

        self._raw_rules = rules
        self._wildcard = wildcard
        self._exact_rules = frozenset(exact_rules)
        self._port_wildcard_rules = frozenset(port_wildcard_rules)

    @property
    def wildcard(self) -> bool:
        return self._wildcard

    @property
    def rules(self) -> tuple[str, ...]:
        return self._raw_rules

    def is_origin_allowed(self, origin: str | None) -> bool:
        """Return True iff the incoming Origin header is permitted by this policy."""
        if self._wildcard:
            return True
        if not origin:
            return False
        parsed = parse_origin(origin)
        if parsed is None:
            return False
        scheme, host, port = parsed
        if (scheme, host, port) in self._exact_rules:
            return True
        if (scheme, host) in self._port_wildcard_rules:
            return True
        return False

    def response_headers(
        self,
        origin: str | None,
        *,
        is_preflight: bool = False,
        forbidden: bool = False,
    ) -> list[tuple[str, str]]:
        """Build response CORS headers for a normal or preflight HTTP request."""
        headers: list[tuple[str, str]] = []
        if not self._wildcard:
            headers.append(("Vary", "Origin"))

        if forbidden:
            return headers

        if self._wildcard:
            headers.append(("Access-Control-Allow-Origin", "*"))
            headers.append(("Access-Control-Expose-Headers", EXPOSE_HEADERS))
            if is_preflight:
                headers.append(("Access-Control-Allow-Methods", ALLOW_METHODS))
                headers.append(("Access-Control-Allow-Headers", ALLOW_HEADERS))
                headers.append(("Access-Control-Max-Age", PREFLIGHT_MAX_AGE))
            return headers

        if origin and self.is_origin_allowed(origin):
            headers.append(("Access-Control-Allow-Origin", origin))
            headers.append(("Access-Control-Expose-Headers", EXPOSE_HEADERS))
            if is_preflight:
                headers.append(("Access-Control-Allow-Methods", ALLOW_METHODS))
                headers.append(("Access-Control-Allow-Headers", ALLOW_HEADERS))
                headers.append(("Access-Control-Max-Age", PREFLIGHT_MAX_AGE))
        return headers
