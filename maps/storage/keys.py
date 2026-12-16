"""Bucket zone definitions, strict key naming grammar, and MIME mapping."""

from __future__ import annotations

import datetime
import re
from enum import Enum
from pathlib import Path


class BucketZone(str, Enum):
    """Three isolated logical storage zones backed by separate Railway S3 buckets."""

    CANDIDATES = "map-candidates"
    PUBLISHED = "map-published"
    RESTRICTED = "map-restricted"


ASSET_ID_RE = re.compile(r"\A[a-z0-9][a-z0-9._-]{1,80}\Z", re.ASCII)
EDITION_RE = re.compile(r"\A([0-9]{4}-[0-9]{2}-[0-9]{2})\.([0-9]+)\Z", re.ASCII)
BUILD_ID_RE = re.compile(r"\A[a-zA-Z0-9][a-zA-Z0-9._-]{1,63}\Z", re.ASCII)
FILENAME_RE = re.compile(r"\A[a-zA-Z0-9][a-zA-Z0-9._-]{0,127}\Z", re.ASCII)
SERVICE_NAME_RE = re.compile(r"\A[a-z0-9][a-z0-9_-]{1,63}\Z", re.ASCII)
_BACKUP_ISO_DASH_RE = re.compile(
    r"\A([0-9]{4})-([0-9]{2})-([0-9]{2})T([0-9]{2})-([0-9]{2})-([0-9]{2})Z\Z",
    re.ASCII,
)
_BACKUP_COMPACT_RE = re.compile(
    r"\A([0-9]{4})([0-9]{2})([0-9]{2})T([0-9]{2})([0-9]{2})([0-9]{2})Z\Z",
    re.ASCII,
)
BACKUP_TIMESTAMP_RE = re.compile(
    r"\A(?:[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}-[0-9]{2}-[0-9]{2}Z"
    r"|[0-9]{8}T[0-9]{6}Z"
    r"|[0-9]{4}-[0-9]{2}-[0-9]{2}\.[0-9]+)\Z",
    re.ASCII,
)
_PREFIX_SAFE_RE = re.compile(r"\A[A-Za-z0-9._/-]*\Z", re.ASCII)

_ZONE_ROOT_PREFIXES: dict[BucketZone, frozenset[str]] = {
    BucketZone.PUBLISHED: frozenset({"editions", "manifests"}),
    BucketZone.CANDIDATES: frozenset({"builds", "tmp"}),
    BucketZone.RESTRICTED: frozenset({"originals", "working", "backups"}),
}

_CONTENT_TYPES: dict[str, str] = {
    ".pmtiles": "application/vnd.pmtiles",
    ".json": "application/json",
    ".geojson": "application/geo+json",
    ".png": "image/png",
    ".webp": "image/webp",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".pbf": "application/vnd.mapbox-vector-tile",
    ".mvt": "application/vnd.mapbox-vector-tile",
}


def validate_asset_id(value: str) -> str:
    """Validate an asset_id or dataset_id against the V5 manifest identifier contract."""
    if not isinstance(value, str) or not ASSET_ID_RE.match(value) or ".." in value:
        raise ValueError(f"Invalid asset/dataset identifier: {value!r}")
    return value


def validate_dataset_id(value: str) -> str:
    """Validate a restricted dataset_id (same grammar as asset_id)."""
    return validate_asset_id(value)


def validate_edition(value: str) -> str:
    """Validate an immutable edition string (YYYY-MM-DD.N with real calendar date)."""
    if not isinstance(value, str):
        raise ValueError(f"Invalid edition: {value!r}")
    match = EDITION_RE.match(value)
    if not match:
        raise ValueError(f"Invalid edition format (expected YYYY-MM-DD.N): {value!r}")
    date_part = match.group(1)
    try:
        datetime.date.fromisoformat(date_part)
    except ValueError as exc:
        raise ValueError(f"Invalid calendar date in edition: {value!r}") from exc
    return value


def validate_build_id(value: str) -> str:
    """Validate a candidate build identifier."""
    if not isinstance(value, str) or not BUILD_ID_RE.match(value) or ".." in value:
        raise ValueError(f"Invalid build_id: {value!r}")
    return value


def validate_filename(value: str) -> str:
    """Validate a single safe filename segment without separators, traversal, or dotfiles."""
    if not isinstance(value, str) or not value:
        raise ValueError(f"Invalid filename: {value!r}")
    if any(ch in value for ch in ("/", "\\", "%", "\x00")) or ".." in value:
        raise ValueError(f"Unsafe characters or traversal in filename: {value!r}")
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in value):
        raise ValueError(f"Control characters not allowed in filename: {value!r}")
    if not FILENAME_RE.match(value):
        raise ValueError(f"Filename violates naming grammar: {value!r}")
    return value


def validate_service_name(value: str) -> str:
    """Validate a restricted backup service name."""
    if not isinstance(value, str) or not SERVICE_NAME_RE.match(value) or ".." in value:
        raise ValueError(f"Invalid service name: {value!r}")
    return value


def validate_backup_timestamp(value: str) -> str:
    """Validate a restricted backup timestamp segment with real calendar date and UTC time."""
    if not isinstance(value, str) or ".." in value or not BACKUP_TIMESTAMP_RE.match(value):
        raise ValueError(f"Invalid backup timestamp: {value!r}")
    match = _BACKUP_ISO_DASH_RE.match(value) or _BACKUP_COMPACT_RE.match(value)
    if match is not None:
        year, month, day, hour, minute, second = (int(part) for part in match.groups())
        try:
            datetime.datetime(
                year, month, day, hour, minute, second, tzinfo=datetime.timezone.utc
            )
        except ValueError as exc:
            raise ValueError(
                f"Invalid calendar date/time in backup timestamp: {value!r}"
            ) from exc
        return value
    validate_edition(value)
    return value


# --- Published zone key builders ---


def published_edition_key(asset_id: str, edition: str, filename: str) -> str:
    """Build an immutable published asset key: editions/<asset_id>/<edition>/<filename>."""
    return f"editions/{validate_asset_id(asset_id)}/{validate_edition(edition)}/{validate_filename(filename)}"


def published_manifest_key(edition: str) -> str:
    """Build an immutable published edition manifest key: manifests/<edition>/manifest.json."""
    return f"manifests/{validate_edition(edition)}/manifest.json"


def published_current_pointer_key() -> str:
    """Return the mutable live manifest pointer key: manifests/current.json."""
    return "manifests/current.json"


def published_history_key(edition: str) -> str:
    """Build an immutable manifest history snapshot key: manifests/history/<edition>.json."""
    return f"manifests/history/{validate_edition(edition)}.json"


# --- Candidates zone key builders ---


def candidate_asset_key(build_id: str, asset_id: str, edition: str, filename: str) -> str:
    """Build a staged candidate asset key under builds/<build_id>/editions/..."""
    return (
        f"builds/{validate_build_id(build_id)}/editions/"
        f"{validate_asset_id(asset_id)}/{validate_edition(edition)}/{validate_filename(filename)}"
    )


def candidate_manifest_key(build_id: str, edition: str) -> str:
    """Build a staged candidate manifest key under builds/<build_id>/manifests/..."""
    return f"builds/{validate_build_id(build_id)}/manifests/{validate_edition(edition)}/manifest.json"


def candidate_report_key(build_id: str, filename: str) -> str:
    """Build a candidate verification report key under builds/<build_id>/reports/..."""
    return f"builds/{validate_build_id(build_id)}/reports/{validate_filename(filename)}"


def candidate_tmp_key(build_id: str, filename: str) -> str:
    """Build a short-lived scratch key under tmp/<build_id>/<filename>."""
    return f"tmp/{validate_build_id(build_id)}/{validate_filename(filename)}"


# --- Restricted zone key builders ---


def restricted_original_key(dataset_id: str, edition: str, filename: str) -> str:
    """Build a restricted original delivery key under originals/<dataset_id>/<edition>/<filename>."""
    return f"originals/{validate_dataset_id(dataset_id)}/{validate_edition(edition)}/{validate_filename(filename)}"


def restricted_working_key(dataset_id: str, edition: str, filename: str) -> str:
    """Build a restricted working derivative key under working/<dataset_id>/<edition>/<filename>."""
    return f"working/{validate_dataset_id(dataset_id)}/{validate_edition(edition)}/{validate_filename(filename)}"


def restricted_backup_key(service: str, timestamp: str, filename: str) -> str:
    """Build a restricted backup archive key under backups/<service>/<timestamp>/<filename>."""
    return (
        f"backups/{validate_service_name(service)}/"
        f"{validate_backup_timestamp(timestamp)}/{validate_filename(filename)}"
    )


def _check_raw_key_safety(key: str) -> list[str]:
    if not isinstance(key, str) or not key:
        raise ValueError("Object key must be a non-empty string")
    if key.startswith("/") or key.endswith("/") or "//" in key:
        raise ValueError(f"Object key must not have leading, trailing, or empty slashes: {key!r}")
    if any(ch in key for ch in ("\\", "%", "\x00")):
        raise ValueError(f"Unsafe characters in object key: {key!r}")
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in key):
        raise ValueError(f"Control characters in object key: {key!r}")
    parts = key.split("/")
    for part in parts:
        if not part or part in (".", "..") or ".." in part or part.startswith("."):
            raise ValueError(f"Traversal or hidden path segment rejected in key: {key!r}")
    return parts


def validate_key_for_zone(zone: BucketZone, key: str) -> str:
    """Validate that an object key strictly obeys the naming grammar for the given zone."""
    if not isinstance(zone, BucketZone):
        raise ValueError(f"Unknown bucket zone: {zone!r}")
    parts = _check_raw_key_safety(key)

    if zone is BucketZone.PUBLISHED:
        if parts[0] == "editions" and len(parts) == 4:
            validate_asset_id(parts[1])
            validate_edition(parts[2])
            validate_filename(parts[3])
            return key
        if parts[0] == "manifests":
            if parts == ["manifests", "current.json"]:
                return key
            if len(parts) == 3 and parts[2] == "manifest.json":
                validate_edition(parts[1])
                return key
            if len(parts) == 3 and parts[1] == "history" and parts[2].endswith(".json"):
                validate_edition(parts[2][:-5])
                return key
        raise ValueError(f"Key {key!r} is not valid for published zone {zone.value!r}")

    if zone is BucketZone.CANDIDATES:
        if parts[0] == "builds":
            if len(parts) == 6 and parts[2] == "editions":
                validate_build_id(parts[1])
                validate_asset_id(parts[3])
                validate_edition(parts[4])
                validate_filename(parts[5])
                return key
            if len(parts) == 5 and parts[2] == "manifests" and parts[4] == "manifest.json":
                validate_build_id(parts[1])
                validate_edition(parts[3])
                return key
            if len(parts) == 4 and parts[2] == "reports":
                validate_build_id(parts[1])
                validate_filename(parts[3])
                return key
        if parts[0] == "tmp" and len(parts) == 3:
            validate_build_id(parts[1])
            validate_filename(parts[2])
            return key
        raise ValueError(f"Key {key!r} is not valid for candidates zone {zone.value!r}")

    if zone is BucketZone.RESTRICTED:
        if parts[0] in ("originals", "working") and len(parts) == 4:
            validate_dataset_id(parts[1])
            validate_edition(parts[2])
            validate_filename(parts[3])
            return key
        if parts[0] == "backups" and len(parts) == 4:
            validate_service_name(parts[1])
            validate_backup_timestamp(parts[2])
            validate_filename(parts[3])
            return key
        raise ValueError(f"Key {key!r} is not valid for restricted zone {zone.value!r}")

    raise ValueError(f"Unsupported bucket zone: {zone!r}")


def validate_prefix_for_zone(zone: BucketZone, prefix: str) -> str:
    """Validate a ListObjectsV2 prefix against traversal and cross-zone leakage."""
    if not isinstance(zone, BucketZone):
        raise ValueError(f"Unknown bucket zone: {zone!r}")
    if not isinstance(prefix, str):
        raise ValueError(f"Prefix must be a string: {prefix!r}")
    if prefix == "":
        return ""
    if not _PREFIX_SAFE_RE.match(prefix):
        raise ValueError(f"Unsafe or non-ASCII characters in prefix: {prefix!r}")
    if prefix.startswith("/") or "//" in prefix:
        raise ValueError(f"Prefix must not start with '/' or contain '//': {prefix!r}")
    trimmed = prefix[:-1] if prefix.endswith("/") else prefix
    parts = trimmed.split("/")
    for part in parts:
        if not part or part in (".", "..") or ".." in part or part.startswith("."):
            raise ValueError(f"Traversal or hidden segment rejected in prefix: {prefix!r}")
    allowed_roots = _ZONE_ROOT_PREFIXES[zone]
    if parts[0] not in allowed_roots:
        raise ValueError(
            f"Prefix {prefix!r} is outside allowed roots {sorted(allowed_roots)} for zone {zone.value!r}"
        )
    return prefix


def is_immutable_published_key(key: str) -> bool:
    """Return True iff key is an immutable published edition asset or edition manifest."""
    try:
        validate_key_for_zone(BucketZone.PUBLISHED, key)
    except ValueError:
        return False
    return key != published_current_pointer_key()


def parse_published_edition_key(key: str) -> tuple[str, str, str]:
    """Parse editions/<asset_id>/<edition>/<filename> into (asset_id, edition, filename)."""
    validate_key_for_zone(BucketZone.PUBLISHED, key)
    parts = key.split("/")
    if len(parts) != 4 or parts[0] != "editions":
        raise ValueError(f"Not a published edition asset key: {key!r}")
    return parts[1], parts[2], parts[3]


def content_type_for_filename(filename: str) -> str:
    """Return the canonical HTTP Content-Type for a published map asset filename."""
    suffix = Path(filename).suffix.lower()
    return _CONTENT_TYPES.get(suffix, "application/octet-stream")
