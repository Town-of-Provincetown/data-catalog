"""Typed domain exceptions and recursive secret redaction for V5 map publication pipelines."""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from typing import Any

from maps.storage.errors import redact_secrets

_REPEATED_AUTH_SCHEME_RE = re.compile(
    r"(?i)\b(Bearer|Basic)(?:\s+(?:Bearer|Basic))+(?=\s+(?!\[REDACTED\])[^\s,\"'<>}\]]+)",
    re.ASCII,
)

_ASSIGN_AUTH_SCHEME_RE = re.compile(
    r"""(?i)\b([A-Z0-9_]*(?:SECRET_ACCESS_KEY|ACCESS_KEY_ID|SECRET|PASSWORD|TOKEN|API_KEY))(["']?\s*[=:]\s*)(?:Bearer|Basic)\s+(?!\[REDACTED\])[^\s,&"'<>}\]]+""",
    re.ASCII,
)

_STANDALONE_AUTH_SCHEME_RE = re.compile(
    r"(?i)\b(Bearer|Basic)\s+(?!(?:Bearer|Basic)(?:\s|$)|\[REDACTED\])[A-Za-z0-9._~+/=-]{6,}",
    re.ASCII,
)

_COMPOUND_SECRET_PREFIX_RE = re.compile(
    r"(^|[^A-Za-z0-9])((?:AKIA|ASIA)[0-9A-Z]{16}|(?:gh[pousr]_|github_pat_|tsec_|tid_|sk-)[A-Za-z0-9_-]{12,})",
    re.ASCII,
)

_CAMEL_ACRONYM_RE = re.compile(r"([A-Z]+)([A-Z][a-z])", re.ASCII)
_CAMEL_BOUNDARY_RE = re.compile(r"([a-z0-9])([A-Z])", re.ASCII)

_SENSITIVE_KEY_EXACT: frozenset[str] = frozenset(
    {
        "authorization",
        "proxy_authorization",
        "secret",
        "secret_key",
        "access_key",
        "access_key_id",
        "secret_access_key",
        "api_key",
        "apikey",
        "x_api_key",
        "api_token",
        "auth_token",
        "access_token",
        "refresh_token",
        "bearer_token",
        "session_token",
        "security_token",
        "id_token",
        "token",
        "password",
        "passwd",
        "passphrase",
        "credential",
        "credentials",
        "private_key",
        "signing_key",
        "cookie",
        "set_cookie",
    }
)

_SENSITIVE_KEY_RE = re.compile(
    r"(?:^|_)(?:"
    r"authorization|proxy_authorization"
    r"|secret_access_key|secret_key|secret"
    r"|access_key_id|access_key"
    r"|x_api_key|api_?key"
    r"|token"
    r"|password|passwd|passphrase"
    r"|credentials?"
    r"|private_key|signing_key"
    r"|set_cookie|cookie"
    r")\Z",
    re.ASCII,
)

_NON_SENSITIVE_TOKEN_KEYS: frozenset[str] = frozenset(
    {"continuation_token", "next_continuation_token"}
)


def _is_sensitive_key(key: str) -> bool:
    split = _CAMEL_ACRONYM_RE.sub(r"\1_\2", str(key).strip())
    split = _CAMEL_BOUNDARY_RE.sub(r"\1_\2", split)
    norm = re.sub(r"[^a-z0-9]+", "_", split.lower()).strip("_")
    if not norm or norm in _NON_SENSITIVE_TOKEN_KEYS:
        return False
    return norm in _SENSITIVE_KEY_EXACT or _SENSITIVE_KEY_RE.search(norm) is not None


def redact_pipeline_text(text: str, *, extra_secrets: Iterable[str] = ()) -> str:
    """Scrub storage credentials, compound/standalone tokens, Bearer/Basic auth, and local user paths."""
    if not text:
        return ""
    extras = tuple(s for s in extra_secrets if isinstance(s, str) and len(s) >= 4)
    # Normalize doubled auth schemes (e.g. "Authorization: bearer Bearer <tok>") and
    # key=Bearer|Basic <tok> assignments BEFORE redact_secrets() so _AUTH_HEADER_RE /
    # _SECRET_ASSIGN_RE scrub the entire credential without leaving trailing tokens or brackets.
    pre_scrubbed = _REPEATED_AUTH_SCHEME_RE.sub(r"\1", str(text))
    pre_scrubbed = _ASSIGN_AUTH_SCHEME_RE.sub(r"\1\2[REDACTED]", pre_scrubbed)
    scrubbed = redact_secrets(pre_scrubbed, extra_secrets=extras)
    scrubbed = _COMPOUND_SECRET_PREFIX_RE.sub(r"\1[REDACTED]", scrubbed)
    return _STANDALONE_AUTH_SCHEME_RE.sub(r"\1 [REDACTED]", scrubbed)


def redact_obj(value: Any, *, extra_secrets: Iterable[str] = ()) -> Any:
    """Recursively scrub secrets, sensitive mapping keys, and local user paths before JSON serialization."""
    extras = tuple(s for s in extra_secrets if isinstance(s, str) and len(s) >= 4)
    if isinstance(value, str):
        return redact_pipeline_text(value, extra_secrets=extras)
    if isinstance(value, Mapping):
        scrubbed_map: dict[str, Any] = {}
        for raw_k, raw_v in value.items():
            key_str = str(raw_k)
            safe_k = redact_pipeline_text(key_str, extra_secrets=extras)
            if _is_sensitive_key(key_str):
                scrubbed_map[safe_k] = "[REDACTED]"
            else:
                scrubbed_map[safe_k] = redact_obj(raw_v, extra_secrets=extras)
        return scrubbed_map
    if isinstance(value, list):
        return [redact_obj(item, extra_secrets=extras) for item in value]
    if isinstance(value, tuple):
        return [redact_obj(item, extra_secrets=extras) for item in value]
    return value


class PipelineRejectionError(ValueError):
    """Domain rejection raised when a pre-publish gate, rollback guard, or safety check fails.

    Inherits from ``ValueError`` so callers and E2E probes treat all gate/guard refusals as
    clean domain rejections rather than runtime crashes. Messages and structured details are
    always scrubbed via ``redact_pipeline_text`` / ``redact_obj``.
    """

    def __init__(
        self,
        reason: str,
        *,
        code: str = "pipeline_rejected",
        details: Mapping[str, Any] | None = None,
        extra_secrets: Iterable[str] = (),
    ) -> None:
        extras = tuple(s for s in extra_secrets if isinstance(s, str) and len(s) >= 4)
        self.code = str(code).strip() or "pipeline_rejected"
        self.reason = redact_pipeline_text(str(reason), extra_secrets=extras) or self.code
        scrubbed_details = redact_obj(dict(details), extra_secrets=extras) if details else {}
        self.details: dict[str, Any] = (
            scrubbed_details if isinstance(scrubbed_details, dict) else {}
        )
        super().__init__(self.reason)

    def to_dict(self) -> dict[str, Any]:
        """Return a structured, secret-redacted error payload for CLI stderr and JSON reports."""
        payload: dict[str, Any] = {
            "ok": False,
            "rejected": True,
            "status": "rejected",
            "code": self.code,
            "error": self.reason,
            "reason": self.reason,
        }
        if self.details:
            payload["details"] = self.details
        return payload


class PipelineConfigError(PipelineRejectionError):
    """Raised when pipeline environment, timeout, webhook, or topology configuration is invalid."""

    def __init__(
        self,
        reason: str,
        *,
        code: str = "invalid_config",
        details: Mapping[str, Any] | None = None,
        extra_secrets: Iterable[str] = (),
    ) -> None:
        super().__init__(
            reason,
            code=code,
            details=details,
            extra_secrets=extra_secrets,
        )
