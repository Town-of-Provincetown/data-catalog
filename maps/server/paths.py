"""Raw HTTP request-target path security validation and strict route-to-key resolution."""

from __future__ import annotations

from dataclasses import dataclass

from maps.storage.keys import (
    content_type_for_filename,
    published_current_pointer_key,
    published_edition_key,
    published_manifest_key,
)

FORBIDDEN_SEGMENTS: frozenset[str] = frozenset(
    {
        "candidate",
        "candidates",
        "map-candidates",
        "restricted",
        "map-restricted",
        "private",
        "internal",
        "secrets",
        ".git",
        ".env",
        "bucket",
        "buckets",
        "._meta",
    }
)


@dataclass(frozen=True)
class HealthRoute:
    """Liveness endpoint ``/healthz``."""


@dataclass(frozen=True)
class AssetRoute:
    """Validated immutable or pointer object route in ``map-published``."""

    key: str
    content_type: str
    cache_control: str
    immutable: bool = True


@dataclass(frozen=True)
class ForbiddenRoute:
    """Explicitly denied traversal, private zone, encoded, or directory-listing path (HTTP 403)."""

    reason: str


@dataclass(frozen=True)
class NotFoundRoute:
    """Unknown non-forbidden path (HTTP 404)."""


RouteDecision = HealthRoute | AssetRoute | ForbiddenRoute | NotFoundRoute


def resolve_route(
    raw_target: str,
    *,
    immutable_max_age: int = 31536000,
    current_manifest_max_age: int = 60,
) -> RouteDecision:
    """Evaluate raw HTTP request target BEFORE any URL decoding or path normalization.

    Returns a typed route decision. Never permits traversal, percent-encoding,
    backslashes, double slashes, control characters, hidden segments, private/candidate/
    restricted zone names, or bucket/prefix directory listings.
    """
    if not isinstance(raw_target, str) or not raw_target:
        return ForbiddenRoute("empty_target")

    # Reject NUL and ASCII control characters anywhere in the raw request target.
    for ch in raw_target:
        code = ord(ch)
        if code < 0x20 or code == 0x7F:
            return ForbiddenRoute("control_character")

    # Strip query string and fragment without decoding.
    raw_path, _, _ = raw_target.partition("?")
    raw_path, _, _ = raw_path.partition("#")

    if not raw_path.startswith("/"):
        return ForbiddenRoute("invalid_path_prefix")
    if "\\" in raw_path:
        return ForbiddenRoute("backslash")
    if "%" in raw_path:
        return ForbiddenRoute("percent_encoding")
    if "//" in raw_path:
        return ForbiddenRoute("double_slash")

    trimmed = raw_path[1:]
    if not trimmed:
        return ForbiddenRoute("directory_listing")

    has_trailing_slash = trimmed.endswith("/")
    body = trimmed[:-1] if has_trailing_slash else trimmed
    if not body:
        return ForbiddenRoute("directory_listing")
    segments = body.split("/")

    for seg in segments:
        if not seg:
            return ForbiddenRoute("empty_segment")
        if seg in (".", "..") or ".." in seg:
            return ForbiddenRoute("path_traversal")
        lowered = seg.lower()
        if lowered in FORBIDDEN_SEGMENTS:
            return ForbiddenRoute("forbidden_segment")
        if seg.startswith("."):
            return ForbiddenRoute("hidden_segment")

    if raw_path == "/healthz":
        return HealthRoute()

    # Deny root and known API prefix directory listings explicitly with 403.
    if segments == ["v1"] or segments == ["v1", "maps"]:
        return ForbiddenRoute("directory_listing")

    if len(segments) >= 3 and segments[0] == "v1" and segments[1] == "maps":
        section = segments[2]

        if section == "editions":
            if len(segments) in (3, 4, 5):
                return ForbiddenRoute("directory_listing")
            if len(segments) == 6:
                if has_trailing_slash:
                    return ForbiddenRoute("directory_listing")
                asset_id, edition, filename = segments[3], segments[4], segments[5]
                try:
                    key = published_edition_key(asset_id, edition, filename)
                except ValueError:
                    return NotFoundRoute()
                return AssetRoute(
                    key=key,
                    content_type=content_type_for_filename(filename),
                    cache_control=f"public, max-age={immutable_max_age}, immutable",
                    immutable=True,
                )
            return NotFoundRoute()

        if section == "manifests":
            if len(segments) == 3:
                return ForbiddenRoute("directory_listing")
            if len(segments) == 4:
                if segments[3] == "current.json" and not has_trailing_slash:
                    return AssetRoute(
                        key=published_current_pointer_key(),
                        content_type="application/json",
                        cache_control=f"public, max-age={current_manifest_max_age}",
                        immutable=False,
                    )
                if has_trailing_slash or not segments[3].endswith(".json"):
                    return ForbiddenRoute("directory_listing")
                return NotFoundRoute()
            if len(segments) == 5:
                if has_trailing_slash:
                    return ForbiddenRoute("directory_listing")
                if segments[4] != "manifest.json":
                    return NotFoundRoute()
                try:
                    key = published_manifest_key(segments[3])
                except ValueError:
                    return NotFoundRoute()
                return AssetRoute(
                    key=key,
                    content_type="application/json",
                    cache_control=f"public, max-age={immutable_max_age}, immutable",
                    immutable=True,
                )
            return NotFoundRoute()

    return NotFoundRoute()
