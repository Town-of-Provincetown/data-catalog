"""Typed domain exceptions and recursive secret redaction for V5 map publication pipelines."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any

from maps.storage.errors import redact_secrets


def redact_obj(value: Any, *, extra_secrets: Iterable[str] = ()) -> Any:
    """Recursively scrub secrets and local user paths from nested JSON-compatible structures."""
    extras = tuple(s for s in extra_secrets if isinstance(s, str) and len(s) >= 4)
    if isinstance(value, str):
        return redact_secrets(value, extra_secrets=extras)
    if isinstance(value, Mapping):
        return {
            redact_secrets(str(k), extra_secrets=extras): redact_obj(v, extra_secrets=extras)
            for k, v in value.items()
        }
    if isinstance(value, list):
        return [redact_obj(item, extra_secrets=extras) for item in value]
    if isinstance(value, tuple):
        return [redact_obj(item, extra_secrets=extras) for item in value]
    return value


class PipelineRejectionError(ValueError):
    """Domain rejection raised when a pre-publish gate, rollback guard, or safety check fails.

    Inherits from ``ValueError`` so callers and E2E probes treat all gate/guard refusals as
    clean domain rejections rather than runtime crashes. Messages and structured details are
    always scrubbed via ``maps.storage.errors.redact_secrets``.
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
        self.reason = redact_secrets(str(reason), extra_secrets=extras) or self.code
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
